from decimal import Decimal

CENT = Decimal("0.01")


def quantize_money(data):
    """Round Decimals to 2 places (SQLite aggregates can drop the scale)."""
    if isinstance(data, Decimal):
        return data.quantize(CENT)
    if isinstance(data, dict):
        return {k: quantize_money(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [quantize_money(v) for v in data]
    return data


def money_json(data):
    """Same as quantize_money but returns strings, so amounts never become floats in JSON."""
    if isinstance(data, Decimal):
        return str(data.quantize(CENT))
    if isinstance(data, dict):
        return {k: money_json(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [money_json(v) for v in data]
    return data
