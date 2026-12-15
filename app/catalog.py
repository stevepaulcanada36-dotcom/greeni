"""What can be sold, and how it is measured.

Greeni launches with flowers and pooja leaves only: they need no FSSAI
food-safety registration. Vegetables and fruit are built in but stay off until
BOTH the FSSAI licence number is configured (FSSAI_LICENCE) and an admin turns
them on (Settings: sell_veg, sell_fruit). A setting alone can't put food on sale."""
from .services import settings as cfg

CATEGORIES = [  # key, label, setting that switches it on (None = always on)
    ('flower', 'Flowers', None),
    ('leaf', 'Pooja leaves', None),
    ('veg', 'Vegetables', 'sell_veg'),
    ('fruit', 'Fruit', 'sell_fruit'),
]
LABEL = {k: v for k, v, _ in CATEGORIES}

# How Tamil Nadu buys flowers: jasmine by the mulam (a string about an arm's
# length), loose flowers by 100 g, roses and lotus by the piece.
UNITS = [
    ('mulam', 'mulam (string)', 'mulam'),
    ('g100', '100 g', '100 g'),
    ('bunch', 'bunch', 'bunch'),
    ('piece', 'piece', 'pc'),
    ('kg', 'kg', 'kg'),
]
UNIT_LABEL = {k: v for k, v, _ in UNITS}
UNIT_SHORT = {k: s for k, _, s in UNITS}

USES = [('pooja', 'For pooja'), ('hair', 'For hair'), ('garland', 'Garlands'),
        ('decor', 'Decoration'), ('gift', 'Gifting')]
USE_LABEL = dict(USES)

# What a flower is and its colour, chosen by the grower (never guessed from the listing's name). Flowers only;
# leaves have neither. Both may be left empty.
FLOWER_TYPES = [('jasmine', 'Jasmine (malli)'), ('mullai', 'Mullai'), ('kanakambaram', 'Kanakambaram'),
                ('marigold', 'Marigold (samanthi)'), ('rose', 'Rose'), ('chrysanthemum', 'Chrysanthemum (sevanthi)'),
                ('lotus', 'Lotus'), ('sampangi', 'Sampangi'), ('hibiscus', 'Hibiscus (sembaruthi)'),
                ('arali', 'Arali (oleander)'), ('other', 'Other flower')]
FLOWER_TYPE_LABEL = dict(FLOWER_TYPES)
COLOURS = [('white', 'White'), ('yellow', 'Yellow'), ('orange', 'Orange'), ('red', 'Red'), ('pink', 'Pink'),
           ('purple', 'Purple'), ('mixed', 'Mixed')]
COLOUR_LABEL = dict(COLOURS)


def food_allowed():
    from flask import current_app
    return bool((current_app.config.get('FSSAI_LICENCE') or '').strip())


def is_on(key):
    for k, _, setting in CATEGORIES:
        if k == key:
            return setting is None or (food_allowed() and bool(cfg.get(setting)))
    return False


def live_keys():
    return [k for k, _, _ in CATEGORIES if is_on(k)]


def live_categories():
    return [(k, v) for k, v, _ in CATEGORIES if is_on(k)]


def coming_soon():
    return [(k, v) for k, v, _ in CATEGORIES if not is_on(k)]


def unit_step(unit):
    """The smallest amount a buyer can order: quarter kilos, otherwise whole units (mulam, bunch, piece...)."""
    return 0.25 if unit == 'kg' else 1


def on_step(qty, unit):
    import math
    step = unit_step(unit)
    return math.isfinite(qty) and abs(qty / step - round(qty / step)) < 1e-9
