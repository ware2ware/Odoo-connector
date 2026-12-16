from odoo import fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    w2w_state = fields.Selection([
        ('sent', 'Sent to the 3PL'),
        ('review', 'To review'),
        ('done', 'Confirmed by the 3PL'),
    ], string='3PL status', copy=False, readonly=True, index=True)
    w2w_sent_date = fields.Datetime('Sent to the 3PL on', copy=False, readonly=True)
    w2w_note = fields.Text('3PL note', copy=False, readonly=True)

    def w2w_action_resend(self):
        """Send the transfer again with the next exchange (after fixing it)."""
        self.write({'w2w_state': False, 'w2w_sent_date': False, 'w2w_note': False})


class StockMove(models.Model):
    _inherit = 'stock.move'

    w2w_line = fields.Integer('3PL line', copy=False, readonly=True)
