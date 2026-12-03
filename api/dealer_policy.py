"""Active portal dealers. Archived data remains intact for record keeping."""

RETIRED_DEALERS = frozenset({'AMQ', 'SRH', 'MAGIC', 'Smoke Magic', 'SMOKE MAGIC', 'SUPREME'})
RETIRED_SOURCES = frozenset({'arm1', 'srh'})


def active_dealer(dealer):
    return str(dealer).strip().casefold() not in {name.casefold() for name in RETIRED_DEALERS}
