"""Shared report market grouping, including historical El Paso records."""


def market_name(value):
    return 'NEW MEXICO' if ' '.join(str(value or '').upper().split()) == 'EL PASO' else value


def market_aliases(value):
    return ['NEW MEXICO', 'EL PASO'] if market_name(value) == 'NEW MEXICO' else [value]
