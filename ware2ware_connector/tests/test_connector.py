import base64
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.ware2ware_connector.models.w2w_connector import W2wConnector


@tagged('post_install', '-at_install')
class TestWare2wareConnector(TransactionCase):
    """The exchange with a fake ware2ware mailbox: what Odoo sends, and what it does with the confirmations."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        params = cls.env['ir.config_parameter'].sudo()
        params.set_param('ware2ware.enabled', 'True')
        params.set_param('ware2ware.key', 'w2w_' + 'k' * 32)
        params.set_param('ware2ware.url', 'https://app.ware2ware.example')
        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.env.company.id)], limit=1)
        params.set_param('ware2ware.warehouse_id', str(cls.warehouse.id))
        storable = {'is_storable': True} if 'is_storable' in cls.env['product.product']._fields else {'type': 'product'}
        if 'is_storable' in cls.env['product.product']._fields:
            storable['type'] = 'consu'
        cls.chair = cls.env['product.product'].create({'name': 'Oak chair', 'default_code': 'FURN-1001', **storable})
        cls.oil = cls.env['product.product'].create({'name': 'Wood care oil', 'default_code': 'FURN-5001', 'tracking': 'lot', **storable})
        cls.customer = cls.env['res.partner'].create({
            'name': 'Casa Verde Interiors', 'street': '12 Example Street', 'zip': '28001', 'city': 'Madrid',
            'country_id': cls.env.ref('base.es').id,
        })
        cls.supplier = cls.env['res.partner'].create({'name': 'Example Woodworks Ltd', 'ref': 'V-0004'})
        stock = cls.warehouse.lot_stock_id
        cls.env['stock.quant']._update_available_quantity(cls.chair, stock, 20)
        lot = cls.env['stock.lot'].create({'name': 'LOT-2611C', 'product_id': cls.oil.id, 'company_id': cls.env.company.id})
        cls.env['stock.quant']._update_available_quantity(cls.oil, stock, 20, lot_id=lot)

    def setUp(self):
        super().setUp()
        self.calls = []
        self.inbox = []

        def fake_call(_model, route, payload):
            self.calls.append((route, payload))
            if route == 'recibir':
                files, self.inbox = self.inbox, []
                return {'ok': True, 'ficheros': files}
            if route == 'estado':
                return {'ok': True, 'conexion': {'con': 'Operador', 'acordada': True}, 'canal': {'activo': True}}
            return {'ok': True}

        patcher = patch.object(W2wConnector, '_w2w_call', fake_call)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.connector = self.env['w2w.connector']

    def _picking(self, kind, lines):
        ptype = self.warehouse.out_type_id if kind == 'out' else self.warehouse.in_type_id
        partner = self.customer if kind == 'out' else self.supplier
        locations = (ptype.default_location_src_id, self.env.ref('stock.stock_location_customers')) if kind == 'out' else \
            (self.env.ref('stock.stock_location_suppliers'), ptype.default_location_dest_id)
        picking = self.env['stock.picking'].create({
            'picking_type_id': ptype.id, 'partner_id': partner.id, 'origin': 'S00087' if kind == 'out' else 'P00023',
            'location_id': locations[0].id, 'location_dest_id': locations[1].id,
            'move_ids': [(0, 0, {
                **({'name': product.name} if 'name' in self.env['stock.move']._fields else {}),
                'product_id': product.id, 'product_uom_qty': qty, 'product_uom': product.uom_id.id,
                'location_id': locations[0].id, 'location_dest_id': locations[1].id,
            }) for product, qty in lines],
        })
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _sent(self, prefix):
        files = [p for route, p in self.calls if route == 'enviar' and p['nombre'].startswith(prefix)]
        return [base64.b64decode(f['contenido_b64']).decode() for f in files]

    def _confirm(self, name, text):
        self.inbox.append({'nombre': name, 'contenido_b64': base64.b64encode(text.encode()).decode()})

    def test_nothing_without_opt_in(self):
        self.env['ir.config_parameter'].sudo().set_param('ware2ware.enabled', False)
        self._picking('out', [(self.chair, 4)])
        self.connector._w2w_cron()
        self.assertEqual(self.calls, [])

    def test_sends_orders_receipts_and_products(self):
        out = self._picking('out', [(self.chair, 4), (self.oil, 2)])
        receipt = self._picking('in', [(self.chair, 40)])
        self.connector._w2w_cron()
        orders = self._sent('ORDERS_')
        self.assertEqual(len(orders), 1)
        lines = orders[0].strip().split('\r\n')
        self.assertTrue(lines[0].startswith('ORDER_NUMBER;CUSTOMER_REF;ORDER_DATE;DELIVERY_DATE;'))
        lines = lines[:1] + [line for line in lines if line.startswith('%s;' % out.name)]  # the demo data has orders too
        self.assertEqual(len(lines), 3)
        self.assertIn('%s;S00087;' % out.name, lines[1])
        self.assertIn(';Casa Verde Interiors;12 Example Street;28001;Madrid;ES;1;FURN-1001;4.000;', lines[1])
        self.assertIn(';2;FURN-5001;2.000;', lines[2])
        inbound = self._sent('INBOUND_')
        self.assertIn('%s;P00023;' % receipt.name, inbound[0])
        self.assertIn(';V-0004;Example Woodworks Ltd;1;FURN-1001;40.000;', inbound[0])
        items = self._sent('ITEMS_')
        self.assertIn('FURN-1001;Oak chair;', items[0])
        self.assertEqual((out | receipt).mapped('w2w_state'), ['sent', 'sent'])
        self.assertEqual(self.env['w2w.message'].search_count([('direction', '=', 'out')]), 3)
        # Sent once only
        self.calls.clear()
        self.connector._w2w_cron()
        self.assertFalse(self._sent('ORDERS_'))
        self.assertFalse(self._sent('ITEMS_'))

    def _pack(self, product, name, qty):
        if 'packaging_ids' in product._fields:
            return self.env['product.packaging'].create({'name': name, 'product_id': product.id, 'qty': qty})
        uom = self.env['uom.uom'].create({'name': name, 'relative_factor': qty, 'relative_uom_id': product.uom_id.id})
        product.uom_ids = [(4, uom.id)]
        return uom

    def test_units_per_case(self):
        case = self.connector._w2w_units_per_case
        self.assertEqual(case(self.chair), '')
        self._pack(self.chair, 'Box of 12', 12)
        self.assertEqual(case(self.chair), '12')
        # A case and a pallet: which one is the case is said in the settings, never guessed
        self._pack(self.chair, 'Pallet of 480', 480)
        self.assertEqual(case(self.chair), '')
        params = self.env['ir.config_parameter'].sudo()
        params.set_param('ware2ware.items_sent_at', '2026-12-01 00:00:00')
        self.env['res.config.settings'].create({'w2w_enabled': True, 'w2w_case_name': 'box'}).set_values()
        self.assertEqual(case(self.chair), '12')
        self.assertFalse(params.get_param('ware2ware.items_sent_at'))
        self.connector._w2w_cron()
        items = self._sent('ITEMS_')[0].split('\r\n')
        self.assertTrue(items[0].endswith(';WEIGHT_KG;UNITS_PER_CASE'))
        self.assertTrue(next(line for line in items if line.startswith('FURN-1001;')).endswith(';12'))
        self.assertTrue(next(line for line in items if line.startswith('FURN-5001;')).endswith(';'))

    def test_a_new_case_sends_the_product_again(self):
        params = self.env['ir.config_parameter'].sudo()
        self.env.flush_all()
        self.env.cr.execute("UPDATE product_product SET write_date = '2020-01-01'")
        self.env.cr.execute("UPDATE product_template SET write_date = '2020-01-01'")
        self.env.invalidate_all()
        pack = self._pack(self.chair, 'Box of 12', 12)
        self.env.flush_all()
        self.env.cr.execute("UPDATE product_product SET write_date = '2020-01-01'")
        self.env.cr.execute("UPDATE product_template SET write_date = '2020-01-01'")
        self.env.cr.execute("UPDATE %s SET write_date = '2026-12-02' WHERE id = %%s" % pack._table, (pack.id,))
        self.env.invalidate_all()
        params.set_param('ware2ware.items_sent_at', '2026-12-01 00:00:00')
        self.connector._w2w_cron()
        items = ''.join(self._sent('ITEMS_'))
        self.assertIn('FURN-1001;', items)
        self.assertNotIn('FURN-5001;', items)

    def test_full_shipment_validates(self):
        out = self._picking('out', [(self.chair, 4), (self.oil, 2)])
        self.connector._w2w_cron()
        self._confirm('SHIPPED_1.csv', (
            'ORDER_NUMBER;SHIP_DATE;CARRIER;TRACKING;LINE;ITEM_CODE;QUANTITY_SHIPPED;UOM;LOT;EXPIRY_DATE;SSCC\r\n'
            '%(n)s;2026-12-16;Example Express;EX1;1;FURN-1001;4.000;Units;;;306141410000000112\r\n'
            '%(n)s;2026-12-16;Example Express;EX1;2;FURN-5001;2.000;Units;LOT-2611C;;306141410000000112\r\n'
        ) % {'n': out.name})
        self.connector._w2w_cron()
        self.assertEqual(out.state, 'done')
        self.assertEqual(out.w2w_state, 'done')
        self.assertEqual(out.move_ids.filtered(lambda m: m.product_id == self.oil).move_line_ids.lot_id.name, 'LOT-2611C')
        self.assertIn(('recibido', {'nombres': ['SHIPPED_1.csv']}), self.calls)
        message = self.env['w2w.message'].search([('name', '=', 'SHIPPED_1.csv')])
        self.assertEqual(message.state, 'done')

    def test_short_shipment_waits_for_a_person(self):
        out = self._picking('out', [(self.chair, 4)])
        self.connector._w2w_cron()
        self._confirm('SHIPPED_2.csv', (
            'ORDER_NUMBER;SHIP_DATE;CARRIER;TRACKING;LINE;ITEM_CODE;QUANTITY_SHIPPED;UOM;LOT;EXPIRY_DATE;SSCC\r\n'
            '%s;2026-12-16;;;1;FURN-1001;3.000;Units;;;\r\n'
        ) % out.name)
        self.connector._w2w_cron()
        self.assertNotEqual(out.state, 'done')
        self.assertEqual(out.w2w_state, 'review')
        self.assertIn('expects 4.0', out.w2w_note)
        self.assertEqual(out.move_ids.quantity, 3)
        self.assertEqual(self.env['w2w.message'].search([('name', '=', 'SHIPPED_2.csv')]).state, 'review')

    def test_receipt_with_lot_and_expiry(self):
        receipt = self._picking('in', [(self.oil, 60), (self.chair, 10)])
        self.connector._w2w_cron()
        self._confirm('RECEIVED_1.csv', (
            'NOTICE_NUMBER;RECEIPT_DATE;LINE;ITEM_CODE;QUANTITY_RECEIVED;UOM;LOT;EXPIRY_DATE;SSCC;STATUS\r\n'
            '%(n)s;2026-12-19;1;FURN-5001;60.000;Units;LOT-2612N;2028-11-30;306141410000000594;AVAILABLE\r\n'
            '%(n)s;2026-12-19;2;FURN-1001;10.000;Units;;;306141410000000594;AVAILABLE\r\n'
        ) % {'n': receipt.name})
        self.connector._w2w_cron()
        self.assertEqual(receipt.state, 'done')
        lot = self.env['stock.lot'].search([('name', '=', 'LOT-2612N'), ('product_id', '=', self.oil.id)])
        self.assertTrue(lot)

    def test_damaged_goods_and_unknown_lines_are_not_validated(self):
        receipt = self._picking('in', [(self.chair, 10)])
        self.connector._w2w_cron()
        self._confirm('RECEIVED_2.csv', (
            'NOTICE_NUMBER;RECEIPT_DATE;LINE;ITEM_CODE;QUANTITY_RECEIVED;UOM;LOT;EXPIRY_DATE;SSCC;STATUS\r\n'
            '%(n)s;2026-12-19;1;FURN-1001;10.000;Units;;;;DAMAGED\r\n'
            '%(n)s;2026-12-19;2;FURN-9999;1.000;Units;;;;AVAILABLE\r\n'
        ) % {'n': receipt.name})
        self.connector._w2w_cron()
        self.assertEqual(receipt.w2w_state, 'review')
        self.assertIn('DAMAGED', receipt.w2w_note)
        self.assertIn('FURN-9999', receipt.w2w_note)
        self.assertNotEqual(receipt.state, 'done')

    def test_unknown_files_and_repeats(self):
        self._confirm('NOTE.csv', 'A;B\r\n1;2\r\n')
        self.connector._w2w_cron()
        self.assertEqual(self.env['w2w.message'].search([('name', '=', 'NOTE.csv')]).state, 'error')
        self._confirm('NOTE.csv', 'A;B\r\n1;2\r\n')
        self.connector._w2w_cron()
        self.assertEqual(self.env['w2w.message'].search_count([('name', '=', 'NOTE.csv')]), 1)
        self._confirm('SHIPPED_9.csv', (
            'ORDER_NUMBER;SHIP_DATE;CARRIER;TRACKING;LINE;ITEM_CODE;QUANTITY_SHIPPED;UOM;LOT;EXPIRY_DATE;SSCC\r\n'
            'WH/OUT/99999;2026-12-16;;;1;FURN-1001;3.000;Units;;;\r\n'
        ))
        self.connector._w2w_cron()
        message = self.env['w2w.message'].search([('name', '=', 'SHIPPED_9.csv')])
        self.assertEqual(message.state, 'review')
        self.assertIn('no such transfer', message.note)

    SHIPPED = 'ORDER_NUMBER;SHIP_DATE;CARRIER;TRACKING;LINE;ITEM_CODE;QUANTITY_SHIPPED;UOM;LOT;EXPIRY_DATE;SSCC\r\n'

    def test_a_different_confirmation_changes_nothing(self):
        out = self._picking('out', [(self.chair, 4)])
        self.connector._w2w_cron()
        full = self.SHIPPED + '%s;2026-12-16;;;1;FURN-1001;%s;Units;;;\r\n'
        self._confirm('SHIPPED_A.csv', full % (out.name, '4.000'))
        self.connector._w2w_cron()
        self.assertEqual(out.state, 'done')
        # The same again, in another file: nothing to say
        self._confirm('SHIPPED_B.csv', full % (out.name, '4'))
        self.connector._w2w_cron()
        self.assertEqual(self.env['w2w.message'].search([('name', '=', 'SHIPPED_B.csv')]).state, 'done')
        self.assertEqual(out.w2w_state, 'done')
        # Another quantity: a person has to look at it
        self._confirm('SHIPPED_C.csv', full % (out.name, '3.000'))
        self.connector._w2w_cron()
        self.assertEqual(out.w2w_state, 'review')
        self.assertIn('other content', out.w2w_note)
        self.assertEqual(out.move_ids.quantity, 4)
        out.w2w_action_reviewed()
        self.assertEqual(out.w2w_state, 'done')

    def test_a_different_confirmation_is_taken_when_a_person_says_so(self):
        out = self._picking('out', [(self.chair, 4)])
        self.connector._w2w_cron()
        text = self.SHIPPED + '%s;2026-12-16;;;1;FURN-1001;%s;Units;;;\r\n'
        self._confirm('SHIPPED_D.csv', text % (out.name, '3.000'))
        self._confirm('SHIPPED_E.csv', text % (out.name, '4.000'))
        self.connector._w2w_cron()
        self.assertEqual(out.move_ids.quantity, 3)
        self.env['w2w.message'].search([('name', '=', 'SHIPPED_E.csv')]).w2w_action_read_again()
        self.assertEqual(out.state, 'done')

    def test_a_person_who_validates_has_reviewed(self):
        out = self._picking('out', [(self.chair, 4)])
        self.connector._w2w_cron()
        self._confirm('SHIPPED_F.csv', self.SHIPPED + '%s;2026-12-16;;;1;FURN-1001;3.000;Units;;;\r\n' % out.name)
        self.connector._w2w_cron()
        self.assertEqual(out.w2w_state, 'review')
        out.with_context(skip_backorder=True).button_validate()
        self.assertEqual(out.state, 'done')
        self.assertEqual(out.w2w_state, 'done')

    def test_one_failure_does_not_stop_the_rest(self):
        one, two = self._picking('out', [(self.chair, 1)]), self._picking('out', [(self.chair, 2)])
        self.connector._w2w_cron()
        real = type(one).button_validate

        def validate(picking):
            if picking == one:
                raise UserError('Blocked by the company')
            return real(picking)

        for picking, qty in ((one, 1), (two, 2)):
            self._confirm('SHIPPED_%s.csv' % picking.id, self.SHIPPED + '%s;2026-12-16;;;1;FURN-1001;%s;Units;;;\r\n' % (picking.name, qty))
        with patch.object(type(one), 'button_validate', validate):
            self.connector._w2w_cron()
        self.assertEqual(one.w2w_state, 'review')
        self.assertIn('Blocked by the company', one.w2w_note)
        self.assertEqual(two.state, 'done')
        self.assertEqual(len([1 for route, _payload in self.calls if route == 'recibido']), 2)
        # Once fixed, the same file is read again from Odoo
        self.env['w2w.message'].search([('name', '=', 'SHIPPED_%s.csv' % one.id)]).w2w_action_read_again()
        self.assertEqual(one.state, 'done')

    def test_products_can_be_switched_off(self):
        settings = self.env['res.config.settings'].create({})
        self.assertTrue(settings.w2w_send_items)
        settings.w2w_send_items = False
        settings.set_values()
        self.assertFalse(self.env['res.config.settings'].create({}).w2w_send_items)
        self.connector._w2w_cron()
        self.assertFalse(self._sent('ITEMS_'))

    def test_every_product_is_sent(self):
        with patch('odoo.addons.ware2ware_connector.models.w2w_connector.ITEMS_PER_FILE', 1):
            self.connector._w2w_cron()
        sent = ''.join(self._sent('ITEMS_'))
        self.assertIn('FURN-1001;', sent)
        self.assertIn('FURN-5001;', sent)
        names = [p['nombre'] for route, p in self.calls if route == 'enviar']
        self.assertEqual(len(names), len(set(names)))

    def test_nothing_goes_without_knowing_the_warehouse(self):
        self.env['stock.warehouse'].create({'name': 'Own warehouse', 'code': 'OWN'})
        self.env['ir.config_parameter'].sudo().set_param('ware2ware.warehouse_id', False)
        out = self._picking('out', [(self.chair, 4)])
        self.connector._w2w_cron()
        self.assertFalse(self._sent('ORDERS_'))
        self.assertFalse(out.w2w_state)
        with self.assertRaises(UserError):
            self.env['res.config.settings'].create({}).w2w_action_test()

    def test_days_are_those_of_the_warehouse(self):
        self.warehouse.partner_id.tz = 'Europe/Madrid'
        out = self._picking('out', [(self.chair, 4)])
        out.date_deadline = False
        out.move_ids.date_deadline = '2026-12-17 23:30:00'  # already the 18th in Madrid
        self.connector._w2w_cron()
        self.assertIn(';2026-12-18;', self._sent('ORDERS_')[0])

    def test_test_button(self):
        settings = self.env['res.config.settings'].create({})
        action = settings.w2w_action_test()
        self.assertIn('Operador', action['params']['message'])
