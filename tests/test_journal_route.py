from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from app.journal_route import parse_gpx, parse_kml, parse_kmz, parse_route_file


def test_parse_gpx_returns_wgs84_points_and_statistics():
    gpx = b"""<?xml version="1.0"?>
    <gpx version="1.1"><trk><trkseg>
      <trkpt lat="39.1000" lon="117.2000">
        <time>2026-11-26T01:00:00Z</time>
      </trkpt>
      <trkpt lat="39.1010" lon="117.2020">
        <time>2026-11-26T01:01:00Z</time>
      </trkpt>
      <trkpt lat="39.1020" lon="117.2040">
        <time>2026-11-26T01:02:00Z</time>
      </trkpt>
    </trkseg></trk></gpx>"""

    route = parse_gpx(gpx)

    assert route.point_count == 3
    assert route.duration_s == 120
    assert route.distance_m > 250
    assert route.points[0] == {
        "lat": 39.1,
        "lon": 117.2,
        "time": "2026-11-26T01:00:00+00:00",
    }
    assert route.bbox_lat_min == 39.1
    assert route.bbox_lat_max == 39.102
    assert route.bbox_lon_min == 117.2
    assert route.bbox_lon_max == 117.204


def test_parse_gpx_rejects_track_with_fewer_than_two_points():
    gpx = b"""<gpx><trk><trkseg>
      <trkpt lat="39.1" lon="117.2"/>
    </trkseg></trk></gpx>"""

    with pytest.raises(ValueError, match="at least two"):
        parse_gpx(gpx)


def test_parse_gpx_removes_consecutive_duplicate_points():
    gpx = b"""<gpx><trk><trkseg>
      <trkpt lat="39.1" lon="117.2"/>
      <trkpt lat="39.1" lon="117.2"/>
      <trkpt lat="39.11" lon="117.21"/>
    </trkseg></trk></gpx>"""

    route = parse_gpx(gpx)

    assert route.point_count == 2
    assert route.points == [
        {"lat": 39.1, "lon": 117.2, "time": ""},
        {"lat": 39.11, "lon": 117.21, "time": ""},
    ]


def test_parse_gpx_rejects_invalid_xml():
    with pytest.raises(ValueError, match="Invalid GPX"):
        parse_gpx(b"<gpx><trk>")


def test_parse_kml_selects_longest_line_string():
    kml = b"""<?xml version="1.0"?>
    <kml xmlns="http://www.opengis.net/kml/2.2"><Document>
      <Placemark><LineString><coordinates>
        117.2,39.1,0 117.21,39.11,0
      </coordinates></LineString></Placemark>
      <Placemark><LineString><coordinates>
        117.3,39.2,0 117.31,39.21,0 117.32,39.22,0
      </coordinates></LineString></Placemark>
    </Document></kml>"""

    route = parse_kml(kml)

    assert route.point_count == 3
    assert route.points[0] == {"lat": 39.2, "lon": 117.3, "time": ""}


def test_parse_kmz_reads_doc_kml_and_detects_source():
    kml = b"""<kml><Document><Placemark><LineString><coordinates>
      117.2,39.1,0 117.21,39.11,0
    </coordinates></LineString></Placemark></Document></kml>"""
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("doc.kml", kml)

    route = parse_kmz(output.getvalue())
    routed, source = parse_route_file(output.getvalue(), "morning.kmz")

    assert route.point_count == 2
    assert routed.points == route.points
    assert source == "kmz"


def test_parse_kml_track_uses_timestamps():
    kml = b"""<kml xmlns:gx="http://www.google.com/kml/ext/2.2">
      <Document><gx:Track>
        <when>2026-11-26T01:00:00Z</when>
        <when>2026-11-26T01:02:00Z</when>
        <gx:coord>117.2 39.1 0</gx:coord>
        <gx:coord>117.21 39.11 0</gx:coord>
      </gx:Track></Document>
    </kml>"""

    route = parse_kml(kml)

    assert route.point_count == 2
    assert route.duration_s == 120
    assert route.points[0]["time"] == "2026-11-26T01:00:00+00:00"
