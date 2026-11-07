import asyncio
import math
import random
import re
import time
from dataclasses import dataclass, replace

import aiohttp

from env import MAPILLARY_TOKEN

GEOCODE_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
# street level photos, free token from mapillary.com/dashboard/developers
MAPILLARY_API = "https://graph.mapillary.com/images"
GEOCODE_API = "https://nominatim.openstreetmap.org/search"
TIMEOUT = aiohttp.ClientTimeout(total=15)
# a random spot within this far of a place is searched, in a box this wide
SEARCH_RADIUS_KM = 8
BOX_DEG = 0.01

MAX_POINTS = 5000
# points halve about every 1400 km, the same falloff as geoguessr's world map
SCORE_SCALE_KM = 2000
EARTH_RADIUS_KM = 6371

# photos are taken near one of these
PLACES = [
    ("Sydney, Australia", -33.8688, 151.2093), ("Melbourne, Australia", -37.8136, 144.9631),
    ("Perth, Australia", -31.9523, 115.8613), ("Hobart, Australia", -42.8821, 147.3272),
    ("Alice Springs, Australia", -23.6980, 133.8807), ("Auckland, New Zealand", -36.8485, 174.7633),
    ("Queenstown, New Zealand", -45.0312, 168.6626), ("Tokyo, Japan", 35.6762, 139.6503),
    ("Kyoto, Japan", 35.0116, 135.7681), ("Seoul, South Korea", 37.5665, 126.9780),
    ("Shanghai, China", 31.2304, 121.4737), ("Hong Kong", 22.3193, 114.1694),
    ("Taipei, Taiwan", 25.0330, 121.5654), ("Bangkok, Thailand", 13.7563, 100.5018),
    ("Hanoi, Vietnam", 21.0278, 105.8342), ("Singapore", 1.3521, 103.8198),
    ("Jakarta, Indonesia", -6.2088, 106.8456), ("Manila, Philippines", 14.5995, 120.9842),
    ("Mumbai, India", 19.0760, 72.8777), ("Jaipur, India", 26.9124, 75.7873),
    ("Kathmandu, Nepal", 27.7172, 85.3240), ("Dubai, UAE", 25.2048, 55.2708),
    ("Istanbul, Turkey", 41.0082, 28.9784), ("Jerusalem", 31.7683, 35.2137),
    ("Cairo, Egypt", 30.0444, 31.2357), ("Marrakesh, Morocco", 31.6295, -7.9811),
    ("Nairobi, Kenya", -1.2921, 36.8219), ("Cape Town, South Africa", -33.9249, 18.4241),
    ("Lagos, Nigeria", 6.5244, 3.3792), ("Addis Ababa, Ethiopia", 9.0300, 38.7400),
    ("Reykjavik, Iceland", 64.1466, -21.9426), ("Oslo, Norway", 59.9139, 10.7522),
    ("Stockholm, Sweden", 59.3293, 18.0686), ("Helsinki, Finland", 60.1699, 24.9384),
    ("London, United Kingdom", 51.5074, -0.1278), ("Edinburgh, United Kingdom", 55.9533, -3.1883),
    ("Dublin, Ireland", 53.3498, -6.2603), ("Paris, France", 48.8566, 2.3522),
    ("Amsterdam, Netherlands", 52.3676, 4.9041), ("Berlin, Germany", 52.5200, 13.4050),
    ("Prague, Czechia", 50.0755, 14.4378), ("Vienna, Austria", 48.2082, 16.3738),
    ("Zurich, Switzerland", 47.3769, 8.5417), ("Rome, Italy", 41.9028, 12.4964),
    ("Venice, Italy", 45.4408, 12.3155), ("Barcelona, Spain", 41.3874, 2.1686),
    ("Lisbon, Portugal", 38.7223, -9.1393), ("Athens, Greece", 37.9838, 23.7275),
    ("Kraków, Poland", 50.0647, 19.9450), ("Budapest, Hungary", 47.4979, 19.0402),
    ("Moscow, Russia", 55.7558, 37.6173), ("New York, USA", 40.7128, -74.0060),
    ("San Francisco, USA", 37.7749, -122.4194), ("Chicago, USA", 41.8781, -87.6298),
    ("New Orleans, USA", 29.9511, -90.0715), ("Honolulu, USA", 21.3069, -157.8583),
    ("Vancouver, Canada", 49.2827, -123.1207), ("Montreal, Canada", 45.5017, -73.5673),
    ("Mexico City, Mexico", 19.4326, -99.1332), ("Havana, Cuba", 23.1136, -82.3666),
    ("Bogotá, Colombia", 4.7110, -74.0721), ("Lima, Peru", -12.0464, -77.0428),
    ("Cusco, Peru", -13.5320, -71.9675), ("Rio de Janeiro, Brazil", -22.9068, -43.1729),
    ("Buenos Aires, Argentina", -34.6037, -58.3816), ("Santiago, Chile", -33.4489, -70.6693),
]

COORDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*$")


class GeoguessError(Exception):
    pass


@dataclass(frozen=True)
class Photo:
    # url has the file name in it, which often names the place, so the bytes are sent as an upload instead
    url: str
    data: bytes
    lat: float
    lon: float
    place: str
    page: str
    author: str
    license: str


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    # haversine
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def points_for(km: float) -> int:
    return round(MAX_POINTS * math.exp(-km / SCORE_SCALE_KM))


def parse_coords(text: str) -> tuple[float, float] | None:
    match = COORDS.match(text)
    if not match:
        return None
    lat, lon = float(match[1]), float(match[2])
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def pick_photo(images: list[dict], place: str, rng=random) -> Photo | None:
    photos = []
    for image in images:
        # computed_geometry is the gps fix corrected against neighbouring frames
        point = (image.get("computed_geometry") or image.get("geometry") or {}).get("coordinates")
        if not point or image.get("is_pano") or not image.get("thumb_1024_url"):
            continue
        photos.append(Photo(
            url=image["thumb_1024_url"], data=b"", lat=point[1], lon=point[0], place=place,
            page=f"https://www.mapillary.com/app/?pKey={image['id']}&focus=photo",
            author=(image.get("creator") or {}).get("username") or "Unknown", license="CC BY-SA 4.0",
        ))
    return rng.choice(photos) if photos else None


def random_box(lat: float, lon: float, rng=random) -> str:
    # mapillary bbox is "min lon,min lat,max lon,max lat"
    km, angle = SEARCH_RADIUS_KM * math.sqrt(rng.random()), rng.random() * 2 * math.pi
    lat += km * math.cos(angle) / 111
    lon += km * math.sin(angle) / (111 * math.cos(math.radians(lat)))
    return f"{lon - BOX_DEG / 2},{lat - BOX_DEG / 2},{lon + BOX_DEG / 2},{lat + BOX_DEG / 2}"


async def fetch_photo(rng=random, tries: int = 6) -> Photo:
    if not MAPILLARY_TOKEN:
        raise GeoguessError("Geoguess isn't set up, the bot needs a MAPILLARY_TOKEN.")
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        for _ in range(tries):
            place, lat, lon = rng.choice(PLACES)
            params = {"access_token": MAPILLARY_TOKEN, "bbox": random_box(lat, lon, rng), "is_pano": "false",
                      "limit": "50", "fields": "id,thumb_1024_url,geometry,computed_geometry,is_pano,creator"}
            try:
                async with session.get(MAPILLARY_API, params=params) as response:
                    data = await response.json()
                # random spots are often empty, another one usually has photos
                photo = pick_photo(data.get("data", []), place, rng)
                if photo is None:
                    continue
                async with session.get(photo.url) as response:
                    if response.status == 200:
                        return replace(photo, data=await response.read())
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                continue
    raise GeoguessError("Couldn't find a photo right now, try again in a bit.")


_geocode_lock = asyncio.Lock()
_last_geocode = 0.0

async def geocode(query: str) -> tuple[str, float, float] | None:
    # (name, lat, lon) of the best match, coordinates are taken as is
    if coords := parse_coords(query):
        return f"{coords[0]:.4f}, {coords[1]:.4f}", *coords
    global _last_geocode
    async with _geocode_lock:
        # nominatim allows one request a second
        await asyncio.sleep(max(0.0, 1 - (time.monotonic() - _last_geocode)))
        try:
            async with aiohttp.ClientSession(headers={"User-Agent": GEOCODE_USER_AGENT}, timeout=TIMEOUT) as session:
                async with session.get(GEOCODE_API, params={"q": query, "format": "jsonv2", "limit": "1",
                                                                   "accept-language": "en"}) as response:
                    results = await response.json() if response.status == 200 else []
        finally:
            _last_geocode = time.monotonic()
    if not results:
        return None
    return results[0]["display_name"], float(results[0]["lat"]), float(results[0]["lon"])
