#!/usr/bin/env python3
"""Breezy Weather pour Linux — application GTK4/libadwaita.

Reprend l'écran d'accueil de l'app Android Breezy Weather (Material You)
avec Gtk.Application + Gtk.Builder + CSS Material, données Open-Meteo.

Lancement hors Flatpak :  python3 breezy-weather.py
Lancement Flatpak :       voir ../org.breezyweather.BreezyWeather.yml
"""
from __future__ import annotations

import json
import os
import sys
import threading
from datetime import datetime
from pathlib import Path

# weather.py vit à côté de ce script (dev) ou dans /app/bin (Flatpak)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

import weather  # noqa: E402

APP_ID = "org.breezyweather.BreezyWeather"
WEEKDAYS = ["Dim", "Lun", "Mar", "Mer", "Jeu", "Ven", "Sam"]


def resource_dirs() -> list[Path]:
    here = Path(__file__).resolve().parent
    candidates = [
        here,                                            # dev : src/
        here.parent / "share" / "breezy-weather",       # Flatpak : ../share
        Path("/app/share/breezy-weather"),              # Flatpak absolu
        Path.cwd() / "linux-flatpak" / "src",
    ]
    out = []
    for c in candidates:
        if c not in out:
            out.append(c)
    return out


def find_resource(name: str) -> Path:
    for directory in resource_dirs():
        path = directory / name
        if path.exists():
            return path
    raise FileNotFoundError(f"Ressource introuvable : {name} (cherché dans {resource_dirs()})")


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "breezy-weather" / "config.json"


def load_config() -> dict:
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    try:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


class BreezyWindow:
    def __init__(self, app: Adw.Application):
        self.app = app
        self.cfg = load_config()
        self.unit = self.cfg.get("unit", "c")
        self.metric = "conditions"  # conditions | vent | air
        self.data: dict | None = None
        self.place = {
            "name": self.cfg.get("name", "Paris"),
            "country": self.cfg.get("country", "France"),
            "latitude": float(self.cfg.get("latitude", 48.8566)),
            "longitude": float(self.cfg.get("longitude", 2.3522)),
        }

        builder = Gtk.Builder.new_from_file(str(find_resource("main_window.ui")))
        self.window: Adw.ApplicationWindow = builder.get_object("window")
        self.window.set_application(app)
        self.toast_overlay: Adw.ToastOverlay = builder.get_object("toast_overlay")
        self.city_label = builder.get_object("city_label")
        self.updated_label = builder.get_object("updated_label")
        self.card_main = builder.get_object("card_main")
        self.condition_label = builder.get_object("condition_label")
        self.temp_label = builder.get_object("temp_label")
        self.feels_label = builder.get_object("feels_label")
        self.daynight_label = builder.get_object("daynight_label")
        self.warning_box = builder.get_object("warning_box")
        self.warning_label = builder.get_object("warning_label")
        self.daily_box = builder.get_object("daily_box")
        self.daily_chips = builder.get_object("daily_chips")
        self.hourly_box = builder.get_object("hourly_box")
        self.hourly_chips = builder.get_object("hourly_chips")
        self.details_grid = builder.get_object("details_grid")
        self.search_popover = builder.get_object("search_popover")
        self.city_entry = builder.get_object("city_entry")
        self.btn_search = builder.get_object("btn_search")
        self.btn_refresh = builder.get_object("btn_refresh")
        self.btn_menu = builder.get_object("btn_menu")

        self._load_css()
        self._setup_chips()
        self._setup_buttons()
        self._setup_menu()
        self.search_popover.set_parent(self.btn_search)
        self.city_entry.connect("activate", self._on_city_entry)

    # ---- theming -------------------------------------------------------
    def _load_css(self) -> None:
        css_path = find_resource("style.css")
        provider = Gtk.CssProvider()
        provider.load_from_path(str(css_path))
        display = self.window.get_display()
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    # ---- menu ----------------------------------------------------------
    def _setup_menu(self) -> None:
        menu = Gio.Menu()
        menu.append("Actualiser", "app.refresh")
        menu.append("Thème clair / sombre", "app.toggle-theme")
        menu.append("Passer en °F / °C", "app.toggle-unit")
        menu.append("Rechercher une ville", "app.search")
        menu.append("À propos", "app.about")
        self.btn_menu.set_menu_model(menu)

        def add_action(name, callback):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.app.add_action(action)

        add_action("refresh", lambda *_: self.refresh())
        add_action("search", lambda *_: self._open_search())
        add_action("toggle-unit", self._toggle_unit)
        add_action("toggle-theme", self._toggle_theme)
        add_action("about", self._about)
        action = Gio.SimpleAction.new("quit", None)
        action.connect("activate", lambda *_: self.app.quit())
        self.app.add_action(action)

    def _toggle_unit(self, *_args) -> None:
        self.unit = "f" if self.unit == "c" else "c"
        self.cfg["unit"] = self.unit
        save_config(self.cfg)
        self.render()

    def _toggle_theme(self, *_args) -> None:
        manager = Adw.StyleManager.get_default()
        current = manager.get_color_scheme()
        # FORCE_LIGHT=2 / FORCE_DARK=3 (AdwColorScheme)
        manager.set_color_scheme(
            Adw.ColorScheme.FORCE_LIGHT
            if current == Adw.ColorScheme.FORCE_DARK
            else Adw.ColorScheme.FORCE_DARK
        )

    def _about(self, *_args) -> None:
        dialog = Adw.AboutWindow(
            transient_for=self.window,
            application_name="Breezy Weather",
            application_icon=APP_ID,
            developer_name="Breezy Weather (portage Linux/Flatpak)",
            version="1.0.0",
            license_type=Gtk.License.LGPL_3_0,
            comments="Météo Material You sous GTK4/libadwaita, données Open-Meteo.",
            modal=True,
        )
        dialog.present()

    # ---- boutons / recherche ------------------------------------------
    def _setup_buttons(self) -> None:
        self.btn_refresh.connect("clicked", lambda *_: self.refresh())
        self.btn_search.connect("clicked", lambda *_: self._open_search())

    def _open_search(self) -> None:
        self.search_popover.popup()
        self.city_entry.grab_focus()

    def _on_city_entry(self, entry: Gtk.Entry) -> None:
        query = entry.get_text().strip()
        if not query:
            return
        self.search_popover.popdown()
        self._run_async(
            lambda: weather.search_city(query)[:1],
            self._on_search_done,
            "Ville introuvable.",
        )

    def _on_search_done(self, results) -> None:
        if not results:
            self._toast("Ville introuvable.")
            return
        place = results[0]
        self.place = place
        self.cfg.update(place)
        save_config(self.cfg)
        self.refresh()

    # ---- chips Conditions / Air / Vent --------------------------------
    def _setup_chips(self) -> None:
        for container in (self.daily_chips, self.hourly_chips):
            group = None
            for label, metric in (("Conditions", "conditions"),
                                  ("Qualité de l'air", "air"),
                                  ("Vent", "vent")):
                btn = Gtk.ToggleButton(label=label)
                btn.set_css_classes(["chip"])
                if group is None:
                    btn.set_active(True)
                    group = btn
                else:
                    btn.set_group(group)
                btn.connect("toggled", self._on_chip_toggled, metric)
                container.append(btn)

    def _on_chip_toggled(self, btn: Gtk.ToggleButton, metric: str) -> None:
        if not btn.get_active():
            return
        if metric == "air":
            self._toast("Qualité de l'air : bientôt (API dédiée Open-Meteo).")
            return
        self.metric = metric
        self.render()

    # ---- réseau (thread + idle) ----------------------------------------
    def _run_async(self, fn, on_done, error_msg):
        def worker():
            try:
                result = fn()
            except Exception as exc:  # réseau/API
                GLib.idle_add(lambda: self._toast(f"{error_msg} ({exc})"))
                return
            GLib.idle_add(on_done, result)

        threading.Thread(target=worker, daemon=True).start()

    def refresh(self) -> None:
        self.updated_label.set_text("Actualisation…")
        place = dict(self.place)
        self._run_async(
            lambda: weather.fetch_forecast(place["latitude"], place["longitude"]),
            self._on_forecast_done,
            "Données météo indisponibles.",
        )

    def _on_forecast_done(self, data) -> None:
        self.data = data
        self.render()

    # ---- rendu ----------------------------------------------------------
    def render(self) -> None:
        if not self.data:
            return
        data = self.data
        current = data.get("current") or {}
        daily = data.get("daily") or {}
        hourly = data.get("hourly") or {}

        self.city_label.set_text(self.place.get("name") or "Ma position")
        self.updated_label.set_text("À l'instant")

        code = current.get("weather_code", 3)
        is_day = bool(current.get("is_day", 1))
        self.condition_label.set_text(
            weather.weather_label(code) + ("" if is_day else " (nuit)"))
        temp = weather.to_display_temp(current.get("temperature_2m"), self.unit)
        unit = "°F" if self.unit == "f" else "°C"
        self.temp_label.set_text(f"{temp if temp is not None else '—'}{unit}")
        self.feels_label.set_text(
            f"Ressenti {weather.format_temp(current.get('apparent_temperature'), self.unit)}")
        tmax = (daily.get("temperature_2m_max") or [None])[0]
        tmin = (daily.get("temperature_2m_min") or [None])[0]
        self.daynight_label.set_text(
            f"Jour: {weather.format_temp(tmax, self.unit)} • "
            f"Nuit: {weather.format_temp(tmin, self.unit)}")
        self._style_main_card(code, is_day)

        warning = weather.warning_for(current.get("temperature_2m"))
        self.warning_box.set_visible(bool(warning))
        if warning:
            self.warning_label.set_text(warning)

        self._render_daily(daily)
        self._render_hourly(hourly)
        self._render_details(current)

    def _style_main_card(self, code: int, is_day: bool) -> None:
        """Dégradé Material selon condition : classe bg-* définie dans style.css."""
        if not is_day:
            key = "night"
        elif code == 0:
            key = "clear"
        elif 95 <= code <= 99:
            key = "storm"
        elif 71 <= code <= 87:
            key = "snow"
        elif 51 <= code <= 67 or 80 <= code <= 82:
            key = "rain"
        else:
            key = "cloud"
        # Le CSS GTK ne permet pas de changer le dégradé par classe nommée
        # dynamiquement de façon fiable : on applique une classe dédiée.
        for cls in ("bg-clear", "bg-night", "bg-cloud", "bg-rain", "bg-snow", "bg-storm"):
            self.card_main.remove_css_class(cls)
        self.card_main.add_css_class(f"bg-{key}")

    def _metric_value(self, day: dict, i: int) -> tuple[str, float | None, float | None]:
        """Retourne (texte principal, valeur max, valeur min) selon le chip actif."""
        if self.metric == "vent":
            wind = (day.get("wind_speed_10m_max") or [None] * 99)[i]
            return weather.format_wind(wind, self.unit), wind, None
        hi = (day.get("temperature_2m_max") or [None] * 99)[i]
        lo = (day.get("temperature_2m_min") or [None] * 99)[i]
        return weather.format_temp(hi, self.unit), hi, lo

    def _render_daily(self, daily: dict) -> None:
        self._clear(self.daily_box)
        times = daily.get("time") or []
        codes = daily.get("weather_code") or []
        probs = daily.get("precipitation_probability_max") or []
        for i, raw in enumerate(times):
            day_date = datetime.strptime(raw, "%Y-%m-%d")
            # WEEKDAYS commence dimanche ; weekday() Python : lundi=0..dimanche=6
            name = "Aujourd'hui" if i == 0 else WEEKDAYS[(day_date.weekday() + 1) % 7]
            label, hi, lo = self._metric_value(daily, i)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            box.set_size_request(88, -1)
            box.append(self._label(name, "day-name", align_center=True))
            box.append(self._label(day_date.strftime("%d/%m"), "day-date", align_center=True))
            box.append(self._label(weather.weather_icon(codes[i] if i < len(codes) else 3, True),
                                   "day-icon", align_center=True))
            box.append(self._label(label, "day-temp", align_center=True))
            box.append(self._sparkline(hi, lo))
            prob = probs[i] if i < len(probs) and probs[i] is not None else 0
            box.append(self._label(f"{prob}%", "day-precip", align_center=True))
            box.append(self._label(weather.weather_icon(codes[i] if i < len(codes) else 3, False),
                                   "day-night-icon", align_center=True))
            self.daily_box.append(box)

    def _render_hourly(self, hourly: dict) -> None:
        self._clear(self.hourly_box)
        for item in weather.upcoming_hours(hourly, limit=24):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            box.set_size_request(70, -1)
            box.append(self._label(item["time"].strftime("%Hh"), "hour-time", align_center=True))
            box.append(self._label(weather.weather_icon(item["code"] or 3, item["is_day"]),
                                   "hour-icon", align_center=True))
            if self.metric == "vent":
                text = weather.format_wind(item["wind"], self.unit)
                value = item["wind"]
            else:
                text = weather.format_temp(item["temperature"], self.unit)
                value = item["temperature"]
            box.append(self._label(text, "hour-temp", align_center=True))
            box.append(self._sparkline(value, None))
            self.hourly_box.append(box)

    def _render_details(self, current: dict) -> None:
        self._clear(self.details_grid)
        cards = [
            ("💨", "Vent", weather.format_wind(current.get("wind_speed_10m"), self.unit),
             f"De {weather.wind_direction(current.get('wind_direction_10m'))}", "detail-card"),
            ("💧", "Humidité", f"{current.get('relative_humidity_2m', '—')}%",
             "Relative", "detail-card detail-round"),
            ("⚖️", "Pression",
             f"{round(current['pressure_msl'])} hPa" if current.get("pressure_msl") is not None else "—",
             "Au niveau de la mer", "detail-card detail-squircle"),
            ("☀️", "Indice UV",
             f"{round(current['uv_index'])}" if current.get("uv_index") is not None else "—",
             "Indice", "detail-card detail-round"),
            ("☁️", "Nuages", f"{current.get('cloud_cover', '—')}%",
             "Couverture", "detail-card detail-squircle"),
            ("🌧️", "Précipitations", f"{current.get('precipitation', '—')} mm",
             "Actuelles", "detail-card detail-round"),
        ]
        for idx, (icon, title, value, sub, cls) in enumerate(cards):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.set_css_classes(cls.split())
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            head.append(Gtk.Label(label=icon))
            head.append(self._label(title, "detail-title"))
            box.append(head)
            box.append(self._label(value, "detail-value"))
            box.append(self._label(sub, "detail-sub"))
            self.details_grid.attach(box, idx % 2, idx // 2, 1, 1)

    # ---- helpers ---------------------------------------------------------
    @staticmethod
    def _label(text: str, css_class: str | None = None,
               align_center: bool = False) -> Gtk.Label:
        label = Gtk.Label(label=str(text))
        label.set_xalign(0.5 if align_center else 0.0)
        if css_class:
            label.add_css_class(css_class)
        return label

    @staticmethod
    def _clear(container) -> None:
        if isinstance(container, Gtk.Grid):
            child = container.get_child_at(0, 0)
            # GtkGrid n'a pas de remove-all : on retire enfant par enfant
            children = []
            child = container.get_first_child()
            while child is not None:
                children.append(child)
                child = child.get_next_sibling()
            for c in children:
                container.remove(c)
            return
        child = container.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            container.remove(child)
            child = nxt

    def _sparkline(self, value, value2) -> Gtk.DrawingArea:
        """Mini-courbe SVG-like dessinée au Caire (max + min décalée)."""
        area = Gtk.DrawingArea()
        area.set_size_request(72, 64)
        vals = [v for v in (value2, value) if v is not None]
        if not vals:
            return area

        def draw(_area, cr, width, height):
            all_vals = [v for v in (value, value2) if v is not None]
            vmin, vmax = min(all_vals), max(all_vals)
            span = (vmax - vmin) or 1.0
            pad = 8.0

            def point(v, offset=0.0):
                x = pad + offset
                y = height - pad - ((v - vmin) / span) * (height - 2 * pad)
                return x, y

            cr.set_line_width(2.5)
            cr.set_source_rgba(0.15, 0.39, 0.92, 0.9)  # --line-main
            x, y = point(value, 8)
            cr.move_to(x, y)
            if value2 is not None:
                x2, y2 = point(value2, width - 16)
                cr.line_to(x2, y2)
            cr.stroke()
            cr.set_source_rgba(0.58, 0.77, 0.99, 0.45)  # --line-min
            cr.set_line_width(2.0)
            x, y = point(value, 8)
            cr.move_to(x, y + 10)
            if value2 is not None:
                x2, y2 = point(value2, width - 16)
                cr.line_to(x2, y2 + 10)
            cr.stroke()

        area.set_draw_func(draw, None)
        return area

    def _toast(self, text: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast.new(text))

    def present(self) -> None:
        self.window.present()
        self.refresh()


class BreezyApplication(Adw.Application):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._window: BreezyWindow | None = None

    def do_activate(self) -> None:
        if self._window is None:
            self._window = BreezyWindow(self)
            self._window.present()
        else:
            self._window.window.present()


def main() -> int:
    app = BreezyApplication(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
