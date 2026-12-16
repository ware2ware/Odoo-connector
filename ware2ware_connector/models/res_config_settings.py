import logging

from odoo import _, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    w2w_enabled = fields.Boolean(
        string='Exchange with my 3PL through ware2ware',
        config_parameter='ware2ware.enabled',
        help='Nothing is sent to ware2ware until this is ticked.',
    )
    w2w_key = fields.Char(
        string='Mailbox key',
        config_parameter='ware2ware.key',
        help='The key of your ware2ware mailbox (it starts with w2w_). ware2ware shows it once, when you create the mailbox.',
    )
    w2w_url = fields.Char(
        string='ware2ware address',
        config_parameter='ware2ware.url',
        default='https://app.ware2ware.app',
    )
    w2w_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='Warehouse run by the 3PL',
        config_parameter='ware2ware.warehouse_id',
        help='Only the transfers of this warehouse go to the 3PL. Leave it empty to send those of every warehouse.',
    )
    w2w_send_waiting = fields.Boolean(
        string='Send deliveries not yet reserved',
        config_parameter='ware2ware.send_waiting',
        help='The 3PL holds the real stock: send the delivery orders even when Odoo has not reserved the products.',
    )
    w2w_send_items = fields.Boolean(
        string='Send the products',
        config_parameter='ware2ware.send_items',
        default=True,
        help='Send the storable products to the 3PL, and again whenever one changes.',
    )

    def w2w_action_test(self):
        self.ensure_one()
        self.execute()
        try:
            state = self.env['w2w.connector']._w2w_call('estado', {})
        except UserError as error:
            raise UserError(_('ware2ware could not be reached: %s', error.args[0])) from None
        conn = state.get('conexion') or {}
        parts = [_('Connected to ware2ware.')]
        if conn.get('con'):
            parts.append(_('Connection with %s.', conn['con']))
        if conn.get('acordada'):
            parts.append(_('Every point is agreed.'))
        elif conn.get('puntos_abiertos'):
            parts.append(_('%s points still to agree in ware2ware.', conn['puntos_abiertos']))
        if not (state.get('canal') or {}).get('activo'):
            parts.append(_('Start the mailbox in ware2ware to begin exchanging.'))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'ware2ware', 'message': ' '.join(parts), 'type': 'success', 'sticky': False},
        }
