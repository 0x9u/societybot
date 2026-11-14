import asyncio
import random

from utils.games.geoguess import (MAX_POINTS, PLACES, SEARCH_RADIUS_KM, distance_km, points_for, parse_coords,
                                  pick_photo, random_box, geocode)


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


def image(id="1", lon=2.5, lat=1.5, pano=False, thumb="thumb.jpg", computed=None, creator={"username": "Ash"}):
    return {"id": id, "geometry": {"type": "Point", "coordinates": [lon, lat]}, "is_pano": pano,
            "thumb_1024_url": thumb, "computed_geometry": computed, "creator": creator}


def test_pick_photo_skips_panos_and_broken_images():
    images = [image(pano=True), image(thumb=None), {"id": "x"}]
    assert pick_photo(images, "Kyoto") is None
    photo = pick_photo(images + [image()], "Kyoto, Japan", random.Random(0))
    assert photo is not None
    assert (photo.url, photo.lat, photo.lon, photo.place) == ("thumb.jpg", 1.5, 2.5, "Kyoto, Japan")
    assert photo.author == "Ash" and photo.license == "CC BY-SA 4.0"
    assert photo.page == "https://www.mapillary.com/app/?pKey=1&focus=photo"


def test_pick_photo_prefers_computed_geometry_and_unknown_author():
    photo = pick_photo([image(computed={"coordinates": [3.5, 4.5]}, creator=None)], "x")
    assert (photo.lat, photo.lon, photo.author) == (4.5, 3.5, "Unknown")


def test_random_box_stays_near_the_place():
    rng = random.Random(0)
    for _ in range(50):
        west, south, east, north = map(float, random_box(-33.8688, 151.2093, rng).split(","))
        assert 0 < east - west < 0.02 and 0 < north - south < 0.02
        assert distance_km(-33.8688, 151.2093, (south + north) / 2, (west + east) / 2) <= SEARCH_RADIUS_KM + 0.01


def test_geocode_takes_coordinates_without_a_lookup():
    # no network, coordinates never reach nominatim
    assert asyncio.run(geocode("35.01, 135.77")) == ("35.0100, 135.7700", 35.01, 135.77)


def test_places_are_valid():
    assert len({p for p, _, _ in PLACES}) == len(PLACES)
    assert all(-90 <= lat <= 90 and -180 <= lon <= 180 for _, lat, lon in PLACES)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
