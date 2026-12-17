from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote

import httpx

from app.journal_route import ParsedRoute, route_from_points


class ZontesClientError(RuntimeError):
    pass


class ZontesRideNotFound(ZontesClientError):
    pass


@dataclass(frozen=True)
class ZontesRouteResult:
    route: ParsedRoute
    ride_date: str


class ZontesClient:
    auth_base = "https://m.zontes.com/zontespkeapp/api"
    vehicle_base = "https://m.zontes.com/zontesapp/api"
    china_timezone = timezone(timedelta(hours=8))
    _token_cache: dict[str, str] = {}

    def __init__(
        self,
        usercode: str,
        credential: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._usercode = usercode.strip()
        self._credential = credential
        self._cache_key = hashlib.sha256(
            f"{self._usercode}\0{credential}".encode("utf-8")
        ).hexdigest()
        self._token = self._token_cache.get(self._cache_key, "")
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "Accept": "application/json",
                "User-Agent": "okhttp/4.12.0",
            },
            transport=transport,
        )

    def __enter__(self) -> ZontesClient:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()
        self._credential = ""

    def _login(self) -> None:
        response = self._client.post(
            f"{self.auth_base}/auth/oauth2/token",
            data={
                "grant_type": "password",
                "usercode": self._usercode,
                "credential": self._credential,
                "sys": "212",
                "brand": "升仕",
                "lang": "CH",
            },
        )
        payload = self._json(response, "Zontes login failed")
        self._require_success(payload, "Zontes login failed")
        data = payload.get("data")
        token = data.get("accessToken") if isinstance(data, dict) else None
        if not token:
            raise ZontesClientError("Zontes login did not return a token")
        self._token = str(token)
        self._token_cache[self._cache_key] = self._token

    def _vehicle(self) -> dict:
        if not self._token:
            self._login()
        response = self._client.get(
            f"{self.vehicle_base}/pkeapp/motor/getMyMotorList",
            params={"source": "myList"},
            headers={"X-Token": self._token},
        )
        payload = self._json(response, "Zontes vehicle lookup failed")
        if self._token_expired(payload):
            self._token_cache.pop(self._cache_key, None)
            self._token = ""
            self._login()
            response = self._client.get(
                f"{self.vehicle_base}/pkeapp/motor/getMyMotorList",
                params={"source": "myList"},
                headers={"X-Token": self._token},
            )
            payload = self._json(
                response,
                "Zontes vehicle lookup failed",
            )
        self._require_success(payload, "Zontes vehicle lookup failed")
        data = payload.get("data")
        vehicles = data if isinstance(data, list) else []
        valid = [
            vehicle
            for vehicle in vehicles
            if isinstance(vehicle, dict) and self._car_code(vehicle)
        ]
        if not valid:
            raise ZontesClientError("No Zontes vehicle is bound")
        return next(
            (
                vehicle
                for vehicle in valid
                if vehicle.get("isCurrentPke") is True
            ),
            valid[0],
        )

    def fetch_route(self, ride_date: str) -> ZontesRouteResult:
        try:
            selected_date = date.fromisoformat(ride_date)
        except ValueError as exc:
            raise ZontesClientError("Invalid Zontes ride date") from exc
        vehicle = self._vehicle()
        car_code = self._car_code(vehicle)
        start = datetime.combine(
            selected_date,
            time.min,
            tzinfo=self.china_timezone,
        )
        end = start + timedelta(days=1)
        response = self._client.get(
            (
                f"{self.vehicle_base}/pkeapp/hbaseLocation/"
                f"selectByCarCodeInfluxAndHbase/{quote(car_code, safe='')}"
            ),
            params={
                "startTime": start.strftime("%Y-%m-%d %H:%M:%S"),
                "endTime": end.strftime("%Y-%m-%d %H:%M:%S"),
            },
            headers={"X-Token": self._token},
        )
        payload = self._json(response, "Zontes ride lookup failed")
        self._require_success(payload, "Zontes ride lookup failed")
        data = payload.get("data")
        rows = data if isinstance(data, list) else []
        points = [
            point
            for row in rows
            if isinstance(row, dict)
            for point in [self._point(row)]
            if point is not None
        ]
        if len(points) < 2:
            raise ZontesRideNotFound(
                f"No Zontes ride found for {ride_date}"
            )
        try:
            route = route_from_points(points)
        except ValueError as exc:
            raise ZontesClientError(
                "Zontes returned an invalid ride route"
            ) from exc
        return ZontesRouteResult(route=route, ride_date=ride_date)

    @staticmethod
    def _car_code(vehicle: dict) -> str:
        for key in ("pKECode", "pkecode", "carCode"):
            value = str(vehicle.get(key) or "").strip()
            if value:
                return value
        return ""

    def _point(self, row: dict) -> dict | None:
        try:
            lat = float(row["latitude"])
            lon = float(row["longitude"])
        except (KeyError, TypeError, ValueError):
            return None
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            return None
        point_time = str(row.get("time") or "").strip()
        return {
            "lat": lat,
            "lon": lon,
            "time": self._parse_time(point_time),
        }

    def _parse_time(self, value: str) -> str:
        if not value:
            return ""
        try:
            parsed = datetime.fromisoformat(value[:19]).replace(
                tzinfo=self.china_timezone
            )
        except ValueError:
            return ""
        return parsed.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _json(response: httpx.Response, fallback: str) -> dict:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ZontesClientError(fallback) from exc
        if not isinstance(payload, dict):
            raise ZontesClientError(fallback)
        return payload

    @staticmethod
    def _token_expired(payload: dict) -> bool:
        return (
            response_code(payload) == 4000
            and str(payload.get("msg") or "") in {
                "令牌无效",
                "当前资源无权限访问",
            }
        )

    @staticmethod
    def _require_success(payload: dict, fallback: str) -> None:
        if response_code(payload) == 200:
            return
        message = str(payload.get("msg") or "").strip()
        raise ZontesClientError(message or fallback)


def response_code(payload: dict) -> int:
    try:
        return int(payload.get("code"))
    except (TypeError, ValueError):
        return 0
