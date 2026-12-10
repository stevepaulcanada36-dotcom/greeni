"""Pilot areas. People choose an area, never a house address, so sellers'
homes stay private. Coordinates are approximate area centres."""
from math import asin, cos, radians, sin, sqrt

AREAS = {
    # Coimbatore (launch city)
    'cbe-rs-puram': ('RS Puram', 'Coimbatore', 11.0089, 76.9500),
    'cbe-saibaba-colony': ('Saibaba Colony', 'Coimbatore', 11.0247, 76.9420),
    'cbe-vadavalli': ('Vadavalli', 'Coimbatore', 11.0263, 76.9030),
    'cbe-peelamedu': ('Peelamedu', 'Coimbatore', 11.0270, 77.0020),
    'cbe-gandhipuram': ('Gandhipuram', 'Coimbatore', 11.0168, 76.9663),
    'cbe-ganapathy': ('Ganapathy', 'Coimbatore', 11.0390, 76.9760),
    'cbe-ramanathapuram': ('Ramanathapuram', 'Coimbatore', 10.9980, 76.9960),
    'cbe-singanallur': ('Singanallur', 'Coimbatore', 10.9990, 77.0320),
    'cbe-kavundampalayam': ('Kavundampalayam', 'Coimbatore', 11.0460, 76.9450),
    'cbe-thudiyalur': ('Thudiyalur', 'Coimbatore', 11.0790, 76.9440),
    # Chennai (launch city)
    'che-adyar': ('Adyar', 'Chennai', 13.0012, 80.2565),
    'che-besant-nagar': ('Besant Nagar', 'Chennai', 13.0002, 80.2668),
    'che-mylapore': ('Mylapore', 'Chennai', 13.0368, 80.2676),
    'che-t-nagar': ('T. Nagar', 'Chennai', 13.0418, 80.2341),
    'che-kodambakkam': ('Kodambakkam', 'Chennai', 13.0521, 80.2255),
    'che-anna-nagar': ('Anna Nagar', 'Chennai', 13.0850, 80.2101),
    'che-velachery': ('Velachery', 'Chennai', 12.9815, 80.2180),
    'che-perungudi': ('Perungudi', 'Chennai', 12.9654, 80.2461),
    'che-porur': ('Porur', 'Chennai', 13.0382, 80.1565),
    'che-tambaram': ('Tambaram', 'Chennai', 12.9249, 80.1000),
}

# Two homes in the same area are still some way apart.
SAME_AREA_KM = 1.5


def area_name(key):
    a = AREAS.get(key)
    return f'{a[0]}, {a[1]}' if a else 'Area not set'


def distance_km(a, b):
    if a not in AREAS or b not in AREAS:
        return None
    if a == b:
        return SAME_AREA_KM
    _, _, lat1, lon1 = AREAS[a]
    _, _, lat2, lon2 = AREAS[b]
    dlat, dlon = radians(lat2 - lat1), radians(lon2 - lon1)
    h = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return round(2 * 6371 * asin(sqrt(h)), 1)


def grouped():
    """[(city, [(key, name), ...]), ...] for <select> menus."""
    out = {}
    for key, (name, city, _, _) in AREAS.items():
        out.setdefault(city, []).append((key, name))
    return list(out.items())
