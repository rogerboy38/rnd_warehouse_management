"""TASKS-482 H.4: named rules for exceptions, implemented here in code; a Movement Type Master stores only the name.

`RULES` maps a rule name (an option of the Select `named_rule`) to a plain function of this module. A rule gets the
movement code, the stock-entry data set and its rows, and returns None (pass) or (English sentence, Spanish
sentence). Adding a rule = a function here + its name in RULES + the same name in the Select options (a test keeps
the two lists equal). Nothing stored on a record is ever run: the record's text is only a key into RULES.
"""


def source_and_target_differ(code, stock_entry, items):
    """Refuse a row whose source and target warehouse are the same warehouse."""
    for position, row in enumerate(items, start=1):
        source = row.get("s_warehouse") or stock_entry.get("from_warehouse")
        target = row.get("t_warehouse") or stock_entry.get("to_warehouse")
        if source and source == target:
            idx = row.get("idx") or position
            return (
                f"Row {idx} moves stock from warehouse {source} to the same warehouse, "
                f"which movement type {code} does not allow.",
                f"La fila {idx} mueve existencias del almacén {source} al mismo almacén, "
                f"lo que el tipo de movimiento {code} no permite.",
            )
    return None


RULES = {
    "Source and target warehouse differ": source_and_target_differ,
}


def select_options():
    """The options of Movement Type Master.named_rule: empty first (no rule), then every rule name."""
    return "\n" + "\n".join(RULES)


def apply_named_rule(name, code, stock_entry, items):
    """None if the rule passes; otherwise (en, es). An unknown name is refused, never guessed."""
    rule = RULES.get(name)
    if rule is None:
        return (
            f"The named rule {name} of movement type {code} is not implemented in this app.",
            f"La regla nombrada {name} del tipo de movimiento {code} no está implementada en esta aplicación.",
        )
    return rule(code, stock_entry, items)
