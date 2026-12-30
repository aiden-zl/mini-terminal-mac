"""Weather from Open-Meteo, which needs no account or key."""
import unicodedata
from contextlib import contextmanager
from datetime import datetime

from . import config
from .text import one_line

CODES = {
    0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Cloudy", 45: "Fog", 48: "Icy fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle",
    57: "Freezing drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain",
    67: "Freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Light showers", 81: "Showers", 82: "Heavy showers", 85: "Snow showers",
    86: "Heavy snow showers", 95: "Thunderstorm", 96: "Thunderstorm, hail", 99: "Thunderstorm, hail",
}


STATES = dict(zip(
    "al ak az ar ca co ct de fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd oh ok or "
    "pa ri sc sd tn tx ut vt va wa wv wi wy dc us usa".split(),
    "alabama,alaska,arizona,arkansas,california,colorado,connecticut,delaware,florida,georgia,hawaii,idaho,illinois,"
    "indiana,iowa,kansas,kentucky,louisiana,maine,maryland,massachusetts,michigan,minnesota,mississippi,missouri,"
    "montana,nebraska,nevada,new hampshire,new jersey,new mexico,new york,north carolina,north dakota,ohio,oklahoma,"
    "oregon,pennsylvania,rhode island,south carolina,south dakota,tennessee,texas,utah,vermont,virginia,washington,"
    "west virginia,wisconsin,wyoming,district of columbia,united states,united states".split(","), strict=True))
SHORT = STATES | {
    "uk": "united kingdom", "uae": "united arab emirates", "ab": "alberta", "bc": "british columbia", "mb": "manitoba",
    "nb": "new brunswick", "nl": "newfoundland and labrador", "ns": "nova scotia", "nt": "northwest territories",
    "nu": "nunavut", "on": "ontario", "pe": "prince edward island", "qc": "quebec", "sk": "saskatchewan", "yt": "yukon"}


@contextmanager
def _understood():
    """An answer can be anything, such as the sign-in page of a public Wi-Fi."""
    try:
        yield
    except (ValueError, LookupError, TypeError, AttributeError, ArithmeticError, RecursionError):
        raise RuntimeError("The weather service gave an answer I can't read. If this Wi-Fi has a sign-in page, sign in "
                           "there first. If not, try again later.") from None


def _get(url: str, params: dict) -> dict:
    import httpx  # slow to load, so only when needed
    try:
        r = httpx.get(url, params=params, timeout=15)
    except httpx.RequestError:
        raise RuntimeError("Couldn't reach the weather service. Check your internet connection.") from None
    if r.status_code != 200:
        raise RuntimeError(f"The weather service isn't answering properly (error {r.status_code}). Try again later.")
    return r.json()


def _parts(place: str) -> list[str]:
    """What stands between the commas, however it is written: 'Québec, U.S.A.' gives quebec and united states."""
    plain = "".join(c for c in unicodedata.normalize("NFD", place) if unicodedata.category(c) != "Mn")
    parts = (" ".join(p.split()) for p in plain.replace(".", "").casefold().split(","))
    return [SHORT.get(p, p) for p in parts if p]


@_understood()
def _search(name: str) -> list[dict]:
    """Places with this name, best match first. 'Somerset, Kentucky' narrows it as far as it can."""
    # The service matches place names only: 'Somerset, Kentucky' finds nothing.
    wanted, _, extra = name.partition(",")
    data = _get("https://geocoding-api.open-meteo.com/v1/search", {"name": " ".join(wanted.split()), "count": 100})
    found = {}
    for hit in data.get("results") or []:
        if not (hit.get("feature_code") or "PPL").startswith("PPL"):  # parks, airports and so on
            continue
        area = [one_line(hit[k]) for k in ("admin2", "admin1", "country") if hit.get(k)]
        label = ", ".join(dict.fromkeys([*one_line(hit["name"]).split(", "), *area]))
        known = _parts(", ".join([label, *area]))
        known += [k.removesuffix(" county") for k in known]
        lat, lon = float(hit["latitude"]), float(hit["longitude"])
        if not (abs(lat) <= 90 and abs(lon) <= 180):  # also if either is no number
            raise ValueError("not on Earth")
        found.setdefault(label, {
            "id": str(hit.get("id", label)), "name": label, "lat": lat, "lon": lon,
            "people": int(hit.get("population") or 0), "unknown": sum(e not in known for e in _parts(extra))})
    best = min((c["unknown"] for c in found.values()), default=0)
    return [c for c in found.values() if c["unknown"] == best]


def find_cities(name: str) -> list[dict]:
    """Every place that fits, for the user to choose from."""
    return [{k: c[k] for k in ("id", "name", "lat", "lon")} for c in _search(name)]


def find_city(name: str) -> dict:
    """The one place that fits. Picks between several only when one is far bigger than the rest."""
    found = sorted(_search(name), key=lambda c: -c["people"])
    if not found:
        raise RuntimeError(f"Couldn't find a city called {name!r}. Try just the city name.")
    if found[0]["unknown"]:
        raise RuntimeError(f"No place I found fits everything after the comma in {name!r}. Check the spelling, and write "
                           "the state or country out in full.")
    wanted = " ".join(name.partition(",")[0].split()).lower()
    # The service also returns similar names, like Somerset Lakes.
    found = ([c for c in found if _parts(c["name"]) == _parts(name)]  # typed as offered below
             or [c for c in found if c["name"].partition(",")[0].lower() == wanted] or found)
    if len(found) > 1 and found[0]["people"] <= 5 * found[1]["people"]:
        raise RuntimeError(f"There are {len(found)} places that fit. Be more exact, like: city {found[0]['name']}. "
                           f"Or quit and choose from a list in Mini Terminal Setup, or with: {config.command('setup')}")
    return {k: found[0][k] for k in ("name", "lat", "lon")}


@_understood()
def forecast(city: dict) -> str:
    return render(city, _get("https://api.open-meteo.com/v1/forecast", {
        "latitude": city["lat"], "longitude": city["lon"], "timezone": "auto",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "forecast_hours": 24,
        "current": "temperature_2m,apparent_temperature,weather_code",
        "hourly": "temperature_2m,precipitation_probability,weather_code,wind_speed_10m",
    }))


def _whole(value: float | None) -> str:
    return "-" if value is None else str(round(value))


def render(city: dict, data: dict) -> str:
    now, h = data["current"], data["hourly"]
    temps = h["temperature_2m"]
    known = [t for t in temps if t is not None]
    lines = [
        city["name"],
        f"Now {_whole(now['temperature_2m'])}°F, feels like {_whole(now['apparent_temperature'])}°F, "
        f"{CODES.get(now['weather_code'], 'Unknown').lower()}",
        f"Next 24 hours: low {_whole(min(known, default=None))}°F, "
        f"high {_whole(max(known, default=None))}°F",
        "",
        f"{'Time':<11}{'Temp':>6}{'Rain':>7}{'Wind':>9}   Sky",
    ]
    for t, temp, rain, code, wind in zip(h["time"], temps, h["precipitation_probability"],
                                         h["weather_code"], h["wind_speed_10m"]):
        when = datetime.fromisoformat(t).strftime("%a %I %p")
        chance = "-" if rain is None else f"{_whole(rain)}%"
        lines.append(f"{when:<11}{_whole(temp):>5}°{chance:>7}{_whole(wind):>5} mph   "
                     f"{CODES.get(code, 'Unknown')}")
    return "\n".join(lines)
