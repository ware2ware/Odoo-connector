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
    picking_ids = fields.Many2many('stock.picking', string='Transfers', readonly=True)
