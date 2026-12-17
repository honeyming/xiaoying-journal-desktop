from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


def route_coordinate_system(source: str) -> str:
    return "gcj02" if str(source or "").strip().lower() == "zontes" else "wgs84"


@dataclass(frozen=True)
class ParsedRoute:
    points: list[dict]
    point_count: int
    distance_m: float
    duration_s: int
    bbox_lat_min: float
    bbox_lat_max: float
    bbox_lon_min: float
    bbox_lon_max: float


def _haversine_m(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> float:
    radius = 6_371_000.0
    p1 = radians(lat1)
    p2 = radians(lat2)
    delta_lat = radians(lat2 - lat1)
    delta_lon = radians(lon2 - lon1)
    value = (
        sin(delta_lat / 2) ** 2
        + cos(p1) * cos(p2) * sin(delta_lon / 2) ** 2
    )
    return 2 * radius * asin(sqrt(value))


def route_from_points(points: list[dict]) -> ParsedRoute:
    normalized: list[dict] = []
    for point in points:
        try:
            lat = float(point["lat"])
            lon = float(point["lon"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid route point") from exc
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ValueError("Invalid route coordinates")
        normalized_point = {
            "lat": lat,
            "lon": lon,
            "time": str(point.get("time") or ""),
        }
        if (
            normalized
            and normalized[-1]["lat"] == lat
            and normalized[-1]["lon"] == lon
        ):
            continue
        normalized.append(normalized_point)

    if len(normalized) < 2:
        raise ValueError("Route must contain at least two points")

    distance = sum(
        _haversine_m(
            first["lat"],
            first["lon"],
            second["lat"],
            second["lon"],
        )
        for first, second in zip(normalized, normalized[1:])
    )
    timed = [
        datetime.fromisoformat(point["time"])
        for point in normalized
        if point["time"]
    ]
    duration = (
        int((max(timed) - min(timed)).total_seconds())
        if timed
        else 0
    )
    return ParsedRoute(
        points=normalized,
        point_count=len(normalized),
        distance_m=round(distance, 1),
        duration_s=max(0, duration),
        bbox_lat_min=min(point["lat"] for point in normalized),
        bbox_lat_max=max(point["lat"] for point in normalized),
        bbox_lon_min=min(point["lon"] for point in normalized),
        bbox_lon_max=max(point["lon"] for point in normalized),
    )


def parse_gpx(payload: bytes) -> ParsedRoute:
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as exc:
        raise ValueError("Invalid GPX document") from exc

    points: list[dict] = []
    for node in root.findall(".//{*}trkpt"):
        try:
            lat = float(node.attrib["lat"])
            lon = float(node.attrib["lon"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid GPX track point") from exc
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ValueError("Invalid GPX coordinates")
        time_node = node.find("{*}time")
        point_time = ""
        if time_node is not None and time_node.text:
            try:
                point_time = (
                    datetime.fromisoformat(
                        time_node.text.strip().replace("Z", "+00:00")
                    )
                    .astimezone(timezone.utc)
                    .isoformat()
                )
            except ValueError as exc:
                raise ValueError("Invalid GPX timestamp") from exc
        point = {"lat": lat, "lon": lon, "time": point_time}
        if points and points[-1]["lat"] == lat and points[-1]["lon"] == lon:
            continue
        points.append(point)

    try:
        return route_from_points(points)
    except ValueError as exc:
        if "at least two" in str(exc):
            raise ValueError(
                "GPX must contain at least two track points"
            ) from exc
        raise


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _normalize_route_time(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    try:
        return (
            datetime.fromisoformat(text.replace("Z", "+00:00"))
            .astimezone(timezone.utc)
            .isoformat()
        )
    except ValueError as exc:
        raise ValueError("Invalid KML timestamp") from exc


def _kml_coordinate_text_points(text: str) -> list[dict]:
    points: list[dict] = []
    for token in text.replace("\n", " ").split():
        values = token.split(",")
        if len(values) < 2:
            continue
        try:
            lon = float(values[0])
            lat = float(values[1])
        except ValueError as exc:
            raise ValueError("Invalid KML track point") from exc
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ValueError("Invalid KML coordinates")
        if points and points[-1]["lat"] == lat and points[-1]["lon"] == lon:
            continue
        points.append({"lat": lat, "lon": lon, "time": ""})
    return points


def parse_kml(payload: bytes) -> ParsedRoute:
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as exc:
        raise ValueError("Invalid KML document") from exc

    candidates: list[list[dict]] = []
    for node in root.iter():
        if _local_name(node.tag) != "LineString":
            continue
        coordinates = next(
            (
                child
                for child in node.iter()
                if _local_name(child.tag) == "coordinates"
            ),
            None,
        )
        if coordinates is None or not coordinates.text:
            continue
        candidate = _kml_coordinate_text_points(coordinates.text)
        if len(candidate) >= 2:
            candidates.append(candidate)

    for node in root.iter():
        if _local_name(node.tag) != "Track":
            continue
        coordinate_nodes = [
            child for child in node.iter() if _local_name(child.tag) == "coord"
        ]
        when_nodes = [
            child for child in node.iter() if _local_name(child.tag) == "when"
        ]
        candidate: list[dict] = []
        for index, coordinate in enumerate(coordinate_nodes):
            values = (coordinate.text or "").split()
            if len(values) < 2:
                continue
            try:
                lon = float(values[0])
                lat = float(values[1])
            except ValueError as exc:
                raise ValueError("Invalid KML track point") from exc
            if not -90 <= lat <= 90 or not -180 <= lon <= 180:
                raise ValueError("Invalid KML coordinates")
            point_time = (
                _normalize_route_time(when_nodes[index].text)
                if index < len(when_nodes)
                else ""
            )
            if (
                candidate
                and candidate[-1]["lat"] == lat
                and candidate[-1]["lon"] == lon
            ):
                continue
            candidate.append(
                {"lat": lat, "lon": lon, "time": point_time}
            )
        if len(candidate) >= 2:
            candidates.append(candidate)

    if not candidates:
        raise ValueError("KML must contain a LineString or Track")
    route = max(candidates, key=len)
    return route_from_points(route)


def parse_kmz(payload: bytes) -> ParsedRoute:
    try:
        with ZipFile(BytesIO(payload)) as archive:
            names = [
                name
                for name in archive.namelist()
                if name.lower().endswith(".kml")
            ]
            if not names:
                raise ValueError("KMZ must contain a KML document")
            name = next(
                (value for value in names if value.lower() == "doc.kml"),
                names[0],
            )
            info = archive.getinfo(name)
            if info.file_size > 40 * 1024 * 1024:
                raise ValueError("KML document inside KMZ is too large")
            return parse_kml(archive.read(name))
    except BadZipFile as exc:
        raise ValueError("Invalid KMZ archive") from exc


def parse_route_file(
    payload: bytes,
    file_name: str = "",
) -> tuple[ParsedRoute, str]:
    suffix = Path(file_name).suffix.lower()
    if suffix == ".kmz":
        return parse_kmz(payload), "kmz"
    if suffix == ".kml":
        return parse_kml(payload), "kml"
    return parse_gpx(payload), "gpx"
