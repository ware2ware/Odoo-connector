# ware2ware Connector for 3PL Warehouses (Odoo)

Free Odoo module that connects Odoo Inventory with the warehouse of your logistics operator (3PL) through [ware2ware](https://ware2ware.app).

- Sends the delivery orders and expected receipts of one warehouse, and the products, to your 3PL.
- Reads the shipment and receipt confirmations of the 3PL, fills in quantities, lots, expiry dates and tracking number, and validates the transfer. When something does not match, the transfer is left for review instead.
- Your warehouse keeps its own files: ware2ware translates between this module and the format the warehouse already uses.

Nothing is sent until an administrator switches it on in **Inventory › Settings › ware2ware** and pastes the key of the ware2ware mailbox.

## Branches

One branch per Odoo version, as the Odoo Apps store expects:

| Branch | Odoo |
|---|---|
| `17.0` | 17 |
| `18.0` | 18 |
| `19.0` | 19 |

The module is in the `ware2ware_connector` folder of each branch.

## Tests

```
odoo-bin -d test_db -i ware2ware_connector --test-tags=/ware2ware_connector --stop-after-init
```

## License

LGPL-3. Provided as is, without warranties.
