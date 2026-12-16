{
    'name': 'ware2ware Connector for 3PL Warehouses',
    'version': '17.0.1.0.0',
    'summary': 'Send delivery orders, receipts and products to your 3PL warehouse and get its confirmations back, in the format your warehouse already uses',
    'description': """
Free connector between Odoo Inventory and the warehouse of your logistics operator (3PL), through ware2ware.

* Sends the delivery orders and the expected receipts of one warehouse, and the products, to your 3PL.
* Reads the shipment and receipt confirmations of the 3PL: sets the quantities, lots and expiry dates and validates the transfer.
  When something does not match, it does not validate: the transfer is marked for review.
* Your 3PL does not have to adapt to any format: ware2ware translates between this connector and the files the
  warehouse already uses, after both sides agree each difference.

Nothing is sent until you switch it on in the settings and paste the key of your ware2ware mailbox.
""",
    'category': 'Inventory/Inventory',
    'author': 'ware2ware',
    'website': 'https://ware2ware.app',
    'license': 'LGPL-3',
    'depends': ['stock'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron.xml',
        'views/res_config_settings_views.xml',
        'views/w2w_message_views.xml',
        'views/stock_picking_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
}
