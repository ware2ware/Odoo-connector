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

    w2w_confirmed = fields.Char('What the 3PL confirmed', copy=False, readonly=True)

    def _action_done(self):
        # A person who validates a transfer marked for review has reviewed it
        answer = super()._action_done()
        self.filtered(lambda p: p.w2w_state == 'review' and p.state == 'done').w2w_action_reviewed()
        return answer

    def w2w_action_reviewed(self):
        self.write({'w2w_state': 'done', 'w2w_note': False})

    def w2w_action_resend(self):
        """Send the transfer again with the next exchange. ware2ware lets it through when the 3PL never got it or when
        it says the same; an order the 3PL already has is not changed by sending it with other content."""
        self.write({'w2w_state': False, 'w2w_sent_date': False, 'w2w_note': False})


class StockMove(models.Model):
    _inherit = 'stock.move'

    w2w_line = fields.Integer('3PL line', copy=False, readonly=True)
