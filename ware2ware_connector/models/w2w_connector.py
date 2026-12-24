"""The exchange with the 3PL warehouse through the ware2ware mailbox.

Every few minutes (ir_cron_w2w_exchange) and only when switched on in the settings:

1. Products: the storable products that changed since the last time, in ITEMS.
2. Delivery orders (ORDERS) and expected receipts (INBOUND) of the warehouse run by the 3PL.
3. The confirmations of the 3PL (SHIPPED and RECEIVED): the quantities, lots and expiry dates go into
   the transfer, which is validated when everything matches. When something does not match, nothing
   is validated: the transfer is marked «To review» with a note that says why.

The files follow odoo/formato/ware2ware_odoo_interface.md (CSV with «;»). ware2ware translates them to
and from the files the 3PL already uses. Nothing here picks, scans or moves stock inside the warehouse:
that is the job of the 3PL's own system.
"""
import base64
import csv
import hashlib
import io
import json
import logging
from collections import defaultdict
from datetime import datetime

import psycopg2
import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.modules import module as odoo_module
from odoo.tools import float_compare

_logger = logging.getLogger(__name__)

COLUMNS = {
    'items': ['ITEM_CODE', 'DESCRIPTION', 'EAN', 'UOM', 'WEIGHT_KG', 'UNITS_PER_CASE'],
    'orders': ['ORDER_NUMBER', 'CUSTOMER_REF', 'ORDER_DATE', 'DELIVERY_DATE', 'SHIP_TO_CODE', 'SHIP_TO_NAME', 'ADDRESS',
               'POSTAL_CODE', 'CITY', 'COUNTRY', 'LINE', 'ITEM_CODE', 'QUANTITY', 'UOM'],
    'inbound': ['NOTICE_NUMBER', 'PURCHASE_ORDER', 'EXPECTED_DATE', 'SUPPLIER_CODE', 'SUPPLIER_NAME', 'LINE', 'ITEM_CODE',
                'QUANTITY', 'UOM', 'LOT', 'EXPIRY_DATE'],
}
PREFIX = {'items': 'ITEMS', 'orders': 'ORDERS', 'inbound': 'INBOUND'}
OK_STATUS = ('', 'AVAILABLE')
TIMEOUT = 30
ITEMS_PER_FILE = 5000


def _clean(value, size=80):
    """A value for one CSV cell: no separators, no line breaks, not too long."""
    text = '' if value in (None, False) else str(value)
    return ' '.join(text.replace(';', ',').split())[:size]


def _qty(value):
    text = (value or '').strip().replace(' ', '')
    if not text:
        return 0.0
    if ',' in text and '.' not in text:
        text = text.replace(',', '.')
    return float(text)


def _date(value):
    text = (value or '').strip()[:10]
    if not text:
        return False
    # At noon, so the day is the same one in every time zone Odoo may show it in
    return datetime.strptime(text, '%Y-%m-%d').replace(hour=12)


def _fingerprint(rows, qty_field):
    """What a confirmation says about one transfer, whatever the order of its lines or the name of its file."""
    said = []
    for row in rows:
        try:
            qty = '%.3f' % _qty(row.get(qty_field))
        except ValueError:
            qty = row.get(qty_field)
        said.append([row.get('LINE', ''), row.get('ITEM_CODE', ''), qty, row.get('UOM', ''), row.get('LOT', ''),
                     row.get('EXPIRY_DATE', '')[:10], row.get('SSCC', ''), row.get('STATUS', '').upper()])
    return hashlib.sha256(json.dumps(sorted(said)).encode()).hexdigest()


class W2wConnector(models.AbstractModel):
    _name = 'w2w.connector'
    _description = 'ware2ware connector'

    # ------------------------------------------------------------------ settings and calls
    @api.model
    def _w2w_param(self, key, default=False):
        return self.env['ir.config_parameter'].sudo().get_param('ware2ware.%s' % key, default)

    @api.model
    def _w2w_url(self):
        url = (self._w2w_param('url') or 'https://app.ware2ware.app').strip().rstrip('/')
        local = url.startswith(('http://localhost', 'http://127.0.0.1'))
        if not url.startswith('https://') and not local:
            raise UserError(_('The ware2ware address must start with https://'))
        return url

    @api.model
    def _w2w_call(self, route, payload):
        """One call to the ware2ware mailbox. Returns its JSON answer or raises UserError."""
        key = (self._w2w_param('key') or '').strip()
        if not key:
            raise UserError(_('Paste the key of your ware2ware mailbox first.'))
        try:
            answer = requests.post(
                '%s/api/buzon/%s' % (self._w2w_url(), route),
                json=payload,
                headers={'Authorization': 'Bearer %s' % key, 'User-Agent': 'ware2ware-odoo/1.0'},
                timeout=TIMEOUT,
            )
        except requests.RequestException as error:
            raise UserError(str(error)) from None
        try:
            data = answer.json()
        except ValueError:
            data = {}
        if answer.status_code != 200 or not data.get('ok'):
            raise UserError(data.get('error') or 'HTTP %s' % answer.status_code)
        return data

    def _w2w_rollback(self):
        # A step that fails leaves nothing half done; what earlier steps sent is already kept (committed)
        if not getattr(odoo_module, 'current_test', None):
            self.env.cr.rollback()

    def _w2w_commit(self):
        # Each file sent or read is kept at once, so a later failure does not send it twice
        if not getattr(odoo_module, 'current_test', None):
            self.env.cr.commit()  # pylint: disable=invalid-commit

    # ------------------------------------------------------------------ the scheduled exchange
    @api.model
    def _w2w_cron(self):
        if not self._w2w_param('enabled') or not self._w2w_param('key'):
            return
        # Each step on its own: what cannot be sent does not stop the confirmations from being read
        for step in (self._w2w_send_items, self._w2w_send_transfers, self._w2w_receive):
            try:
                step()
            except UserError as error:
                _logger.warning('ware2ware: %s', error.args[0])
                self._w2w_rollback()
            except Exception:
                _logger.exception('ware2ware: a step of the exchange stopped')
                self._w2w_rollback()

    @api.model
    def _w2w_item_code(self, product):
        return product.default_code or 'ODOO-%s' % product.id

    @api.model
    def _w2w_storable_domain(self):
        products = self.env['product.product']
        if 'is_storable' in products._fields:  # Odoo 18 and later
            return [('is_storable', '=', True)]
        return [('type', '=', 'product')]

    @api.model
    def _w2w_packaging_field(self):
        # Odoo 19 has no product.packaging any more: the packagings of a product are units of measure
        return 'packaging_ids' if 'packaging_ids' in self.env['product.product']._fields else 'uom_ids'

    @api.model
    def _w2w_units_per_case(self, product):
        """How many units the case of a product holds, or nothing when Odoo does not say it for sure.

        With one packaging, that is the case. With several (inner box, case, pallet) the settings say how the case is
        called; without that nothing is sent, because a pallet taken for a case would multiply every quantity.
        """
        named = (self._w2w_param('case_name') or '').strip().lower()
        if self._w2w_packaging_field() == 'packaging_ids':
            packs = [(pack.name, pack.qty) for pack in product.packaging_ids]
        else:
            packs = [(uom.name, uom._compute_quantity(1, product.uom_id, round=False, raise_if_failure=False)) for uom in product.uom_ids]
        if len(packs) > 1:
            packs = [pack for pack in packs if named and named in (pack[0] or '').lower()]
        sizes = {round(qty, 6) for _name, qty in packs}
        size = sizes.pop() if len(sizes) == 1 else 0
        return str(int(size)) if size >= 1 and size == int(size) else ''

    @api.model
    def _w2w_csv(self, kind, rows):
        out = io.StringIO()
        writer = csv.writer(out, delimiter=';', lineterminator='\r\n')
        writer.writerow(COLUMNS[kind])
        writer.writerows(rows)
        return out.getvalue()

    @api.model
    def _w2w_send_file(self, kind, rows, pickings=None, part=0):
        content = self._w2w_csv(kind, rows)
        name = '%s_%s%s.csv' % (PREFIX[kind], fields.Datetime.now().strftime('%Y%m%d_%H%M%S'), '_%s' % (part + 1) if part else '')
        self._w2w_call('enviar', {'nombre': name, 'contenido_b64': base64.b64encode(content.encode('utf-8')).decode()})
        self.env['w2w.message'].sudo().create({
            'name': name, 'direction': 'out', 'kind': kind, 'state': 'sent', 'content': content,
            'picking_ids': [(6, 0, pickings.ids)] if pickings else False,
        })
        return name

    @api.model
    def _w2w_send_items(self):
        if self._w2w_param('send_items', 'True') == 'False':
            return
        last = self._w2w_param('items_sent_at')
        domain = self._w2w_storable_domain()
        if last:
            changed = ['write_date', 'product_tmpl_id.write_date', '%s.write_date' % self._w2w_packaging_field()]
            domain = domain + ['|'] * (len(changed) - 1) + [(field, '>', last) for field in changed]
        now = fields.Datetime.to_string(fields.Datetime.now())
        products = self.env['product.product'].search(domain, order='id')
        for start in range(0, len(products), ITEMS_PER_FILE):
            rows = [[
                _clean(self._w2w_item_code(p), 30), _clean(p.display_name if not p.default_code else p.name),
                _clean(p.barcode, 14), _clean(p.uom_id.name, 20), '%.3f' % (p.weight or 0.0),
                self._w2w_units_per_case(p),
            ] for p in products[start:start + ITEMS_PER_FILE]]
            self._w2w_send_file('items', rows, part=start // ITEMS_PER_FILE)
        self.env['ir.config_parameter'].sudo().set_param('ware2ware.items_sent_at', now)
        self._w2w_commit()

    @api.model
    def _w2w_warehouse(self):
        """The warehouse run by the 3PL. With several and none chosen nothing is sent: the 3PL would get orders of the others."""
        Warehouse = self.env['stock.warehouse'].sudo()
        chosen = Warehouse.browse(int(self._w2w_param('warehouse_id') or 0)).exists()
        if not chosen:
            every = Warehouse.search([], limit=2)
            chosen = every if len(every) == 1 else Warehouse
        if not chosen:
            raise UserError(_('Choose in the settings which warehouse the 3PL runs.'))
        return chosen

    @api.model
    def _w2w_day(self, picking, when):
        """The day of a date for the people of the warehouse. Odoo keeps dates in UTC: near midnight it is another day."""
        company = picking.company_id
        zones = (picking.picking_type_id.warehouse_id.partner_id.tz, company.partner_id.tz, picking.user_id.tz,
                 picking.create_uid.tz, company.resource_calendar_id.tz)
        zone = next((z for z in zones if z), 'UTC')
        return fields.Datetime.context_timestamp(self.with_context(tz=zone), when).strftime('%Y-%m-%d')

    @api.model
    def _w2w_pickings_to_send(self, code):
        states = ['assigned']
        if code == 'outgoing' and self._w2w_param('send_waiting'):
            states = ['confirmed', 'waiting', 'assigned']
        domain = [('picking_type_code', '=', code), ('w2w_state', '=', False), ('state', 'in', states),
                  ('picking_type_id.warehouse_id', '=', self._w2w_warehouse().id)]
        return self.env['stock.picking'].search(domain, order='id', limit=500)

    @api.model
    def _w2w_lines(self, picking):
        """The moves of a transfer, numbered as the 3PL will see them (LINE)."""
        moves = picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')).sorted('id')
        for number, move in enumerate(moves, start=1):
            move.w2w_line = number
        return moves

    @api.model
    def _w2w_qty(self, move):
        return move.product_uom._compute_quantity(move.product_uom_qty, move.product_id.uom_id)

    @api.model
    def _w2w_party(self, partner):
        return _clean(partner.ref or ('P%s' % partner.id if partner else ''), 20), _clean(partner.name if partner else '')

    @api.model
    def _w2w_send_transfers(self):
        for code, kind in (('outgoing', 'orders'), ('incoming', 'inbound')):
            pickings = self._w2w_pickings_to_send(code)
            if not pickings:
                continue
            rows = []
            for picking in pickings:
                rows.extend(self._w2w_rows(picking, kind))
            self._w2w_send_file(kind, rows, pickings)
            pickings.write({'w2w_state': 'sent', 'w2w_sent_date': fields.Datetime.now(), 'w2w_note': False})
            self._w2w_commit()

    @api.model
    def _w2w_rows(self, picking, kind):
        rows = []
        partner = picking.partner_id
        code, name = self._w2w_party(partner)
        when = self._w2w_day(picking, picking.date_deadline or picking.scheduled_date or fields.Datetime.now())
        for move in self._w2w_lines(picking):
            product = move.product_id
            item = [str(move.w2w_line), _clean(self._w2w_item_code(product), 30), '%.3f' % self._w2w_qty(move), _clean(product.uom_id.name, 20)]
            if kind == 'orders':
                address = ', '.join(x for x in (partner.street, partner.street2) if x)
                rows.append([
                    _clean(picking.name, 30), _clean(picking.origin, 30), self._w2w_day(picking, picking.create_date), when,
                    code, name, _clean(address), _clean(partner.zip, 10), _clean(partner.city, 40),
                    _clean(partner.country_id.code, 2),
                ] + item)
            else:
                lots = move.move_line_ids.mapped(lambda ml: ml.lot_id.name or ml.lot_name)
                lot = _clean(lots[0], 40) if len(set(lots)) == 1 and lots[0] else ''
                rows.append([_clean(picking.name, 30), _clean(picking.origin, 30), when, code, name] + item + [lot, ''])
        return rows

    # ------------------------------------------------------------------ what the 3PL confirms
    @api.model
    def _w2w_receive(self):
        for _batch in range(10):
            files = self._w2w_call('recibir', {'max': 20}).get('ficheros') or []
            if not files:
                return
            for item in files:
                self._w2w_apply_file(item['nombre'], base64.b64decode(item.get('contenido_b64') or ''))
                self._w2w_commit()
                self._w2w_call('recibido', {'nombres': [item['nombre']]})

    @api.model
    def _w2w_try(self, function, *args):
        """Runs a step that must not stop the others. Returns (its result, False) or (None, why it failed)."""
        try:
            with self.env.cr.savepoint():
                return function(*args), False
        except psycopg2.OperationalError:
            raise  # Odoo is busy: nothing is kept, and the file is read again next time
        except Exception as error:
            _logger.warning('ware2ware: %s', error, exc_info=not isinstance(error, UserError))
            return None, str(error.args[0] if error.args else error)

    @api.model
    def _w2w_apply_file(self, name, data):
        """Reads one file from the 3PL. The same file twice (same name and content) is read once."""
        Message = self.env['w2w.message'].sudo()
        digest = hashlib.sha256(data).hexdigest()
        if Message.search_count([('direction', '=', 'in'), ('name', '=', name),
                                 '|', ('digest', '=', digest), ('note', '=like', '%' + digest)]):
            return Message.browse()
        text = data.decode('utf-8-sig', errors='replace')
        return Message.create({'name': name, 'direction': 'in', 'content': text, 'digest': digest, **self._w2w_read(text)})

    @api.model
    def _w2w_read(self, text, again=False):
        """Applies the text of a file. Whatever happens, returns how it ended: the values of its record."""
        vals, why = self._w2w_try(self._w2w_read_rows, text, again)
        return vals or {'kind': 'unknown', 'state': 'error', 'note': _('This file could not be read: %s', why)}

    @api.model
    def _w2w_read_rows(self, text, again):
        reader = csv.DictReader(io.StringIO(text), delimiter=';')
        header = {h.strip().upper() for h in (reader.fieldnames or [])}
        # a line with more cells than the header has them under the key None: they are left out
        rows = [{k.strip().upper(): (v or '').strip() for k, v in row.items() if k} for row in reader]
        if {'ORDER_NUMBER', 'QUANTITY_SHIPPED'} <= header:
            kind, ref, code = 'shipped', 'ORDER_NUMBER', 'outgoing'
        elif {'NOTICE_NUMBER', 'QUANTITY_RECEIVED'} <= header:
            kind, ref, code = 'received', 'NOTICE_NUMBER', 'incoming'
        else:
            return {'kind': 'unknown', 'state': 'error',
                    'note': _('This file is neither a shipment nor a receipt confirmation.')}
        groups = defaultdict(list)
        for row in rows:
            groups[row.get(ref, '')].append(row)
        # Transfers of different companies may share their reference: only the warehouse of the 3PL counts
        warehouse = self._w2w_warehouse()
        notes, pickings, state = [], self.env['stock.picking'], 'done'
        for number, lines in groups.items():
            picking = self.env['stock.picking'].search([
                ('name', '=', number), ('picking_type_code', '=', code),
                ('picking_type_id.warehouse_id', '=', warehouse.id)], limit=1)
            if not picking:
                notes.append(_('%s: there is no such transfer in Odoo.', number or '?'))
                state = 'review'
                continue
            pickings |= picking
            answer, failed = self._w2w_try(self._w2w_apply_picking, picking, lines, kind, again)
            result, why = answer or ('review', failed)
            if failed:
                picking.write({'w2w_state': 'review', 'w2w_note': failed})
            if result != 'done':
                state = 'review'
                notes.append('%s: %s' % (picking.name, why))
        return {'kind': kind, 'state': state, 'note': '\n'.join(notes), 'picking_ids': [(6, 0, pickings.ids)]}

    @api.model
    def _w2w_lot(self, product, name, expiry, company):
        Lot = self.env['stock.lot']
        lot = Lot.search([('product_id', '=', product.id), ('name', '=', name), ('company_id', 'in', [company.id, False])], limit=1)
        if not lot:
            vals = {'product_id': product.id, 'name': name, 'company_id': company.id}
            if expiry and 'expiration_date' in Lot._fields:
                vals['expiration_date'] = expiry
            lot = Lot.create(vals)
        return lot

    @api.model
    def _w2w_apply_picking(self, picking, rows, kind, again=False):
        """Puts what the 3PL confirms into the transfer. Returns ('done' | 'review', why).

        A transfer is confirmed one way only. The same confirmation may come again as often as the 3PL likes;
        a different one changes nothing until a person reads that file again (again=True)."""
        qty_field = 'QUANTITY_SHIPPED' if kind == 'shipped' else 'QUANTITY_RECEIVED'
        said = _fingerprint(rows, qty_field)
        closed = picking.state in ('done', 'cancel')
        if picking.w2w_confirmed == said and (closed or not again):
            return 'done', ''
        if closed or (picking.w2w_confirmed and not again):
            why = _('the 3PL had already confirmed it with other content; nothing was changed.') if picking.w2w_confirmed \
                else _('it is already %s in Odoo; nothing was changed.', picking.state)
            picking.write({'w2w_state': 'review', 'w2w_note': '\n'.join(x for x in (picking.w2w_note, why) if x)})
            return 'review', why
        picking.w2w_confirmed = said
        moves = picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel'))
        by_line = {m.w2w_line: m for m in moves if m.w2w_line}
        by_code = defaultdict(lambda: self.env['stock.move'])
        for move in moves:
            by_code[self._w2w_item_code(move.product_id)] |= move
        notes = []
        got = defaultdict(list)
        for row in rows:
            code = row.get('ITEM_CODE', '')
            try:
                qty = _qty(row.get(qty_field))
                expiry = _date(row.get('EXPIRY_DATE'))
            except ValueError:
                notes.append(_('line %s: a quantity or a date cannot be read.', row.get('LINE') or code))
                continue
            line = row.get('LINE', '')
            move = by_line.get(int(line)) if line.isdigit() else None
            if not move or self._w2w_item_code(move.product_id) != code:
                move = by_code[code][:1] if code in by_code else None
            if not move:
                notes.append(_('%s is not in this transfer.', code or '?'))
                continue
            unit = row.get('UOM', '')
            if unit and unit != move.product_id.uom_id.name:
                notes.append(_('%(item)s comes in %(unit)s, not in %(ours)s.', item=code, unit=unit, ours=move.product_id.uom_id.name))
                continue
            status = row.get('STATUS', '').upper()
            if status not in OK_STATUS:
                notes.append(_('%(item)s: the 3PL says %(status)s.', item=code, status=status))
            if qty > 0:
                got[move].append((qty, row.get('LOT', ''), expiry))
        tracking = next((r.get('TRACKING') for r in rows if r.get('TRACKING')), '')
        if tracking and 'carrier_tracking_ref' in picking._fields:
            picking.carrier_tracking_ref = tracking[:64]

        for move in moves:
            product = move.product_id
            entries = got.get(move, [])
            move.move_line_ids.unlink()
            for qty, lot, expiry in entries:
                vals = {
                    'move_id': move.id, 'picking_id': picking.id, 'product_id': product.id,
                    'product_uom_id': product.uom_id.id, 'location_id': move.location_id.id,
                    'location_dest_id': move.location_dest_id.id, 'quantity': qty, 'picked': True,
                }
                if product.tracking != 'none':
                    if not lot:
                        notes.append(_('%s needs a lot and the 3PL sent none.', self._w2w_item_code(product)))
                    else:
                        vals['lot_id'] = self._w2w_lot(product, lot, expiry, picking.company_id).id
                self.env['stock.move.line'].create(vals)
            done = sum(q for q, _lot, _exp in entries)
            wanted = self._w2w_qty(move)
            if float_compare(done, wanted, precision_rounding=product.uom_id.rounding):
                notes.append(_('%(item)s: Odoo expects %(wanted)s, the 3PL confirms %(done)s.',
                               item=self._w2w_item_code(product), wanted=wanted, done=done))
            move.picked = bool(entries)

        if notes:
            picking.write({'w2w_state': 'review', 'w2w_note': '\n'.join(notes)})
            return 'review', ' '.join(notes)
        answer = picking.with_context(skip_backorder=True, skip_sms=True, skip_expired=True).button_validate()
        if answer is not True and picking.state != 'done':
            picking.write({'w2w_state': 'review', 'w2w_note': _('Odoo asks for a confirmation before validating it.')})
            return 'review', _('Odoo asks for a confirmation before validating it.')
        picking.write({'w2w_state': 'done', 'w2w_note': False})
        return 'done', ''
