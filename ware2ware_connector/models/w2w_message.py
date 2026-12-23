from odoo import fields, models


class W2wMessage(models.Model):
    """A file exchanged with the 3PL through ware2ware, with its content, kept as a record."""

    _name = 'w2w.message'
    _description = 'File exchanged with the 3PL warehouse'
    _order = 'id desc'

    name = fields.Char('File', required=True, readonly=True)
    direction = fields.Selection([('out', 'Sent to the 3PL'), ('in', 'Received from the 3PL')], required=True, readonly=True)
    kind = fields.Selection([
        ('items', 'Products'),
        ('orders', 'Delivery orders'),
        ('inbound', 'Expected receipts'),
        ('shipped', 'Shipment confirmation'),
        ('received', 'Receipt confirmation'),
        ('unknown', 'Unknown'),
    ], required=True, readonly=True)
    state = fields.Selection([
        ('sent', 'Sent'),
        ('done', 'Done'),
        ('review', 'To review'),
        ('error', 'Error'),
    ], required=True, readonly=True)
    content = fields.Text(readonly=True)
    note = fields.Text(readonly=True)
    digest = fields.Char('SHA-256', readonly=True, index=True)
    picking_ids = fields.Many2many('stock.picking', string='Transfers', readonly=True)

    def w2w_action_read_again(self):
        """Read the file once more, after a person has fixed what stopped it."""
        for message in self.filtered(lambda m: m.direction == 'in' and m.state in ('review', 'error')):
            message.sudo().write(self.env['w2w.connector']._w2w_read(message.content or '', again=True))
