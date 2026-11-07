import asyncio
import random

from utils.games.geoguess import (MAX_POINTS, PLACES, distance_km, points_for, parse_coords, pick_photo, geocode)


def test_distance_km():
    assert distance_km(0, 0, 0, 0) == 0
    # sydney to london is about 16,990 km
    assert 16900 < distance_km(-33.8688, 151.2093, 51.5074, -0.1278) < 17100
    # one degree of longitude at the equator is about 111 km, across the date line too
    assert 110 < distance_km(0, 179.5, 0, -179.5) < 112


def test_points_fall_with_distance():
    assert points_for(0) == MAX_POINTS
    assert points_for(100) > points_for(1000) > points_for(10000) >= 0
    assert MAX_POINTS * 0.45 < points_for(1400) < MAX_POINTS * 0.55
    assert points_for(20000) < 100


def test_parse_coords():
    assert parse_coords("35.01, 135.77") == (35.01, 135.77)
    assert parse_coords("-33.9 151.2") == (-33.9, 151.2)
    assert parse_coords(" -12,-77 ") == (-12.0, -77.0)
    for bad in ("Kyoto", "91, 0", "0, 181", "1, 2, 3", ""):
        assert parse_coords(bad) is None, bad


def page(title, mime="image/jpeg", width=1024, coords=True, artist="<a href='x'>Ash</a>"):
    return {"title": title,
            "coordinates": [{"lat": 1.5, "lon": 2.5}] if coords else None,
            "imageinfo": [{"mime": mime, "width": width, "url": "full.jpg", "thumburl": "thumb.jpg",
                           "extmetadata": {"Artist": {"value": artist}, "LicenseShortName": {"value": "CC BY-SA 4.0"}}}]}


def test_pick_photo_skips_maps_small_and_ungeotagged():
    pages = [page("File:Map of Kyoto.jpg"), page("File:Logo.jpg"), page("File:Tiny.jpg", width=300),
             page("File:Drawing.png", mime="image/png"), page("File:No coords.jpg", coords=False)]
    assert pick_photo(pages, "Kyoto") is None
    photo = pick_photo(pages + [page("File:Kyoto street.jpg")], "Kyoto, Japan", random.Random(0))
    assert photo is not None
    assert (photo.url, photo.lat, photo.lon, photo.place) == ("thumb.jpg", 1.5, 2.5, "Kyoto, Japan")
    assert photo.author == "Ash" and photo.license == "CC BY-SA 4.0"
    assert photo.page == "https://commons.wikimedia.org/wiki/File:Kyoto_street.jpg"


def test_pick_photo_unknown_author():
    assert pick_photo([page("File:A.jpg", artist="")], "x").author == "Unknown"


def test_geocode_takes_coordinates_without_a_lookup():
    # no network: coordinates never reach nominatim
    assert asyncio.run(geocode("35.01, 135.77")) == ("35.0100, 135.7700", 35.01, 135.77)


def test_places_are_valid():
    assert len({p for p, _, _ in PLACES}) == len(PLACES)
    assert all(-90 <= lat <= 90 and -180 <= lon <= 180 for _, lat, lon in PLACES)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
