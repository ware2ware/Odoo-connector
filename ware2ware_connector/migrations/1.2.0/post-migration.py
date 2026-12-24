def migrate(cr, version):
    """The products carry their units per case from this version on: they all go once more, with it."""
    cr.execute("DELETE FROM ir_config_parameter WHERE key = 'ware2ware.items_sent_at'")
