#!/usr/bin/env python3
"""Gnomy Weather pour Linux — application GTK4/libadwaita.

Reprend l'écran d'accueil de l'app Android Gnomy Weather (Material You)
avec Gtk.Application + Gtk.Builder + CSS Material, données Open-Meteo.

Lancement hors Flatpak :  python3 gnomy-weather.py
Lancement Flatpak :       voir ../org.gnomyweather.GnomyWeather.yml
"""
from __future__ import annotations

import json
import math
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

APP_ID = "org.gnomyweather.GnomyWeather"
WEEKDAYS = ["Dim", "Lun", "Mar", "Mer", "Jeu", "Ven", "Sam"]


def resource_dirs() -> list[Path]:
    here = Path(__file__).resolve().parent
    candidates = [
        here,                                            # dev : src/
        here.parent / "share" / "gnomy-weather",       # Flatpak : ../share
        Path("/app/share/gnomy-weather"),              # Flatpak absolu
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
    return Path(base) / "gnomy-weather" / "config.json"


def load_config() -> dict:
    # Migration : anciens réglages (Breezy Weather) repris si présents.
    candidates = [
        config_path(),
        config_path().parent.parent / "breezy-weather" / "config.json",
    ]
    for candidate in candidates:
        try:
            return json.loads(candidate.read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


def save_config(cfg: dict) -> None:
    try:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp_color(c1, c2, t: float):
    return tuple(_lerp(c1[i], c2[i], t) for i in range(3))


def weather_bg_key(code: int, is_day: bool) -> str:
    """Clé de palette du fond animé selon un code météo WMO."""
    if 95 <= code <= 99:
        return "storm"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    if code in (45, 48):
        return "fog"
    if not is_day:
        return "night" if code <= 2 else "cloud"
    if code == 0:
        return "clear"
    if code <= 2:
        return "partly"
    return "cloud"


def _set_on_light(widget, is_light: bool) -> None:
    """Bascule la classe CSS "on-light-bg" (texte sombre sur fond clair)."""
    if widget is None:
        return
    if is_light:
        widget.add_css_class("on-light-bg")
    else:
        widget.remove_css_class("on-light-bg")


def _hash01(n: float) -> float:
    """Nombre pseudo-aléatoire déterministe dans [0, 1) pour les particules."""
    x = math.sin(n * 127.1 + 311.7) * 43758.5453
    return x - math.floor(x)


class AnimatedBackground:
    """Fond Material animé (dégradé + cercles dérivants + effets météo).

    La palette change selon la condition actuelle (transition douce de
    ~1,5 s), les effets (soleil, pluie, neige, étoiles, brouillard…)
    sont dessinés au Caire dans le drawfunc du GtkDrawingArea.

    Signature GTK4/PyGObject du drawfunc : (area, cr, width, height, data).
    """

    PALETTES = {
        #            haut                    bas
        "clear":  ((0.30, 0.54, 0.86), (0.63, 0.79, 0.95)),
        "partly": ((0.37, 0.51, 0.73), (0.18, 0.24, 0.39)),
        "cloud":  ((0.45, 0.52, 0.62), (0.24, 0.30, 0.39)),
        "fog":    ((0.62, 0.68, 0.75), (0.43, 0.48, 0.56)),
        "rain":   ((0.24, 0.32, 0.48), (0.10, 0.14, 0.22)),
        "snow":   ((0.52, 0.66, 0.84), (0.79, 0.87, 0.95)),
        "storm":  ((0.17, 0.17, 0.29), (0.05, 0.05, 0.10)),
        "night":  ((0.05, 0.08, 0.20), (0.11, 0.15, 0.31)),
    }

    def __init__(self, area: Gtk.DrawingArea, on_luminance=None):
        self.area = area
        self.key = "partly"
        self._from = self.PALETTES[self.key]
        self._to = self.PALETTES[self.key]
        self._t0 = GLib.get_monotonic_time()
        self._on_luminance = on_luminance
        self._is_light: bool | None = None
        area.set_draw_func(self._draw, None)
        self._timeout_id = GLib.timeout_add(50, self._tick)
        area.connect("destroy", self._on_area_destroy)

    def _on_area_destroy(self, *_args) -> None:
        GLib.source_remove(self._timeout_id)

    def set_condition(self, key: str) -> None:
        if key == self.key or key not in self.PALETTES:
            return
        self._from = self._palette_now()
        self._to = self.PALETTES[key]
        self.key = key
        self._t0 = GLib.get_monotonic_time()
        self.area.queue_draw()

    def _palette_now(self):
        elapsed = (GLib.get_monotonic_time() - self._t0) / 1_500_000.0
        t = min(1.0, max(0.0, elapsed))
        t = t * t * (3 - 2 * t)  # smoothstep
        return (_lerp_color(self._from[0], self._to[0], t),
                _lerp_color(self._from[1], self._to[1], t))

    def _tick(self) -> bool:
        self.area.queue_draw()
        return True

    def _draw(self, area, cr, width, height, data) -> None:
        if width <= 0 or height <= 0:
            return
        t = GLib.get_monotonic_time() / 1_000_000.0
        top, bottom = self._palette_now()
        # Adaptation de la couleur du texte à la luminosité du fond
        luminance = sum(0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
                        for c in (top, bottom)) / 2
        is_light = luminance >= 0.58
        if self._on_luminance is not None and is_light != self._is_light:
            self._is_light = is_light
            self._on_luminance(is_light)

        gradient = cr.create_linear_pattern(0, 0, 0, height)
        gradient.add_color_stop_rgba(0.0, *top, 1.0)
        gradient.add_color_stop_rgba(1.0, *bottom, 1.0)
        cr.set_source(gradient)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        # Grands cercles pâles qui dérivent lentement (motif de la capture)
        scale = max(width, 1) / 430.0
        blobs = [(0.18, 0.02, 150), (0.55, -0.05, 190), (0.85, 0.10, 130),
                 (0.35, 0.28, 110), (0.95, 0.45, 160)]
        for i, (fx, fy, r) in enumerate(blobs):
            x = fx * width + math.sin(t * 0.11 + i * 1.7) * 26
            y = fy * height + math.cos(t * 0.09 + i * 2.3) * 16
            alpha = 0.055 + 0.018 * math.sin(t * 0.35 + i)
            cr.arc(x, y, r * scale, 0, 2 * math.pi)
            cr.set_source_rgba(1.0, 1.0, 1.0, alpha)
            cr.fill()

        key = self.key
        if key == "clear":
            self._draw_sun(cr, width, height, t)
        elif key == "night":
            self._draw_stars(cr, width, height, t)
        elif key in ("rain", "storm"):
            self._draw_rain(cr, width, height, t)
            if key == "storm":
                flash = max(0.0, math.sin(t * 0.6)) ** 24
                if flash > 0.02:
                    cr.set_source_rgba(0.9, 0.92, 1.0, flash * 0.13)
                    cr.rectangle(0, 0, width, height)
                    cr.fill()
        elif key == "snow":
            self._draw_snow(cr, width, height, t)
        elif key == "fog":
            self._draw_fog(cr, width, height, t)
        elif key in ("partly", "cloud"):
            self._draw_clouds(cr, width, height, t)

    @staticmethod
    def _draw_sun(cr, width, height, t) -> None:
        cx, cy = width * 0.78, height * 0.16
        radius = min(width, height) * 0.55 * (1 + 0.03 * math.sin(t * 0.8))
        glow = cr.create_radial_pattern(cx, cy, 10, cx, cy, radius)
        glow.add_color_stop_rgba(0.0, 1.0, 0.85, 0.45)
        glow.add_color_stop_rgba(1.0, 1.0, 0.75, 0.25, 0.0)
        cr.set_source(glow)
        cr.arc(cx, cy, radius, 0, 2 * math.pi)
        cr.fill()

    @staticmethod
    def _draw_stars(cr, width, height, t) -> None:
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.85)
        for i in range(80):
            x = _hash01(i * 3.1) * width
            y = _hash01(i * 7.7) * height * 0.75
            r = 0.8 + _hash01(i * 13.3) * 1.4
            alpha = 0.25 + 0.55 * abs(math.sin(t * (0.6 + _hash01(i)) + i))
            cr.set_source_rgba(1.0, 1.0, 1.0, alpha * 0.8)
            cr.arc(x, y, r, 0, 2 * math.pi)
            cr.fill()

    @staticmethod
    def _draw_rain(cr, width, height, t) -> None:
        cr.set_line_width(1.4)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.18)
        cr.new_path()
        for i in range(46):
            speed = 480 + (i % 5) * 95
            x = ((i * 173 + t * speed) % (width + 90)) - 45
            y = ((i * 311 + t * speed * 1.65) % (height + 60)) - 30
            cr.move_to(x, y)
            cr.line_to(x - 6, y + 18)
        cr.stroke()

    @staticmethod
    def _draw_snow(cr, width, height, t) -> None:
        for i in range(55):
            speed = 35 + _hash01(i * 5.5) * 55
            y = (i * 97 + t * speed) % (height + 10) - 5
            x = _hash01(i * 9.3) * width + math.sin(t * 0.9 + i) * 12
            r = 1.2 + _hash01(i * 3.7) * 2.0
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.75)
            cr.arc(x, y, r, 0, 2 * math.pi)
            cr.fill()

    @staticmethod
    def _draw_fog(cr, width, height, t) -> None:
        for i in range(6):
            y = height * (0.15 + i * 0.15) + math.sin(t * 0.25 + i * 1.4) * 10
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.07)
            cr.rectangle(-20, y, width + 40, 34)
            cr.fill()

    @staticmethod
    def _draw_clouds(cr, width, height, t) -> None:
        for i in range(5):
            cx = ((_hash01(i * 4.1) * width + t * (12 + i * 5)) % (width + 320)) - 160
            cy = height * (0.10 + i * 0.09)
            cr.save()
            cr.translate(cx, cy)
            cr.scale(1.9, 0.55)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.10 - i * 0.01)
            cr.arc(0, 0, 90 + i * 16, 0, 2 * math.pi)
            cr.fill()
            cr.restore()


class GnomyWindow:
    def __init__(self, app: Adw.Application):
        self.app = app
        self.cfg = load_config()
        self.unit = self.cfg.get("unit", "c")
        self.metric = "conditions"  # conditions | vent | air
        self.data: dict | None = None
        # Villes : nouveau format "places" (+ ville courante), avec
        # migration depuis l'ancien format à ville unique.
        self.places: list[dict] = []
        for raw in self.cfg.get("places") or []:
            try:
                self.places.append({
                    "name": raw.get("name") or "Ma position",
                    "country": raw.get("country") or "",
                    "latitude": float(raw["latitude"]),
                    "longitude": float(raw["longitude"]),
                })
            except Exception:
                continue
        if not self.places:
            self.places = [{
                "name": self.cfg.get("name", "Paris"),
                "country": self.cfg.get("country", "France"),
                "latitude": float(self.cfg.get("latitude", 48.8566)),
                "longitude": float(self.cfg.get("longitude", 2.3522)),
            }]
        try:
            self.current_index = int(self.cfg.get("current_index", 0))
        except (TypeError, ValueError):
            self.current_index = 0
        self.current_index = max(0, min(self.current_index, len(self.places) - 1))

        builder = Gtk.Builder.new_from_file(str(find_resource("main_window.ui")))
        self.window: Adw.ApplicationWindow = builder.get_object("window")
        self.window.set_application(app)
        self.toast_overlay: Adw.ToastOverlay = builder.get_object("toast_overlay")
        self.city_label = builder.get_object("city_label")
        self.updated_label = builder.get_object("updated_label")
        self.bg_area = builder.get_object("bg_area")
        self.condition_label = builder.get_object("condition_label")
        self.temp_label = builder.get_object("temp_label")
        self.unit_label = builder.get_object("unit_label")
        self.feels_label = builder.get_object("feels_label")
        self.daynight_label = builder.get_object("daynight_label")
        self.warning_box = builder.get_object("warning_box")
        self.warning_label = builder.get_object("warning_label")
        self.daily_box = builder.get_object("daily_box")
        self.daily_chips = builder.get_object("daily_chips")
        self.hourly_box = builder.get_object("hourly_box")
        self.hourly_chips = builder.get_object("hourly_chips")
        self.hourly_card = builder.get_object("hourly_card")
        self.hourly_title = builder.get_object("hourly_title")
        self.hourly_chart = builder.get_object("hourly_chart")
        self.daily_card = builder.get_object("daily_card")
        self.daily_title = builder.get_object("daily_title")
        self.details_grid = builder.get_object("details_grid")
        self.content_stack = builder.get_object("content_stack")
        self._welcome_page = builder.get_object("welcome_page")
        self._weather_page = builder.get_object("weather_page")
        self.welcome_bg_area = builder.get_object("welcome_bg")
        self.welcome_box = builder.get_object("welcome_box")
        self._welcome_title = builder.get_object("welcome_title")
        self._welcome_sub = builder.get_object("welcome_sub")
        self.welcome_entry = builder.get_object("welcome_entry")
        self._welcome_hint = builder.get_object("welcome_hint")
        self.suggestion_box = builder.get_object("suggestion_box")
        self._hero_box = builder.get_object("hero_box")
        self._content_header = builder.get_object("content_header")
        self.btn_search = builder.get_object("btn_search_sidebar")
        self.city_list = builder.get_object("city_list")
        self._sidebar_title = builder.get_object("sidebar_title")
        self._sidebar_box = builder.get_object("sidebar_box")
        self.btn_refresh = builder.get_object("btn_refresh")
        self.btn_close = builder.get_object("btn_close")
        self.btn_menu = builder.get_object("btn_menu")

        self._load_css()
        self._setup_chips()
        self._setup_buttons()
        self._setup_menu()
        self.welcome_entry.connect("search-changed", self._on_welcome_search_changed)
        self._search_source = None
        self._suggestion_places: list[dict] = []
        self._details_title = builder.get_object("details_title")
        self._footer_label = builder.get_object("footer_label")

        self.city_list.connect("row-activated", self._on_city_row_activated)
        self._apply_css_classes()
        self._render_city_list()
        self._setup_dark()
        self._chart_values: list[int] = []
        self.bg = AnimatedBackground(
            self.bg_area,
            on_luminance=lambda light: _set_on_light(self._hero_box, light),
        )
        self.welcome_bg = AnimatedBackground(
            self.welcome_bg_area,
            on_luminance=lambda light: _set_on_light(self.welcome_box, light),
        )
        self.hourly_chart.set_draw_func(self._draw_hourly_chart, None)
        self._show_welcome()

    @property
    def place(self) -> dict:
        """Ville courante (sélectionnée dans la barre latérale)."""
        return self.places[self.current_index]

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
        menu.append("Fermer la fenêtre", "app.quit")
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
            application_name="Gnomy Weather",
            application_icon=APP_ID,
            developer_name="Gnomy Weather (portage Linux/Flatpak)",
            version="1.0.0",
            license_type=Gtk.License.LGPL_3_0,
            comments="Météo Material You sous GTK4/libadwaita, données Open-Meteo.",
            modal=True,
        )
        dialog.present()

    # ---- boutons / recherche ------------------------------------------
    def _setup_buttons(self) -> None:
        self.btn_refresh.connect("clicked", lambda *_: self.refresh())
        self.btn_close.connect("clicked", lambda *_: self.app.quit())
        self.btn_search.connect("clicked", lambda *_: self._open_search())

    # ---- Navigation accueil / météo ------------------------------------
    def _show_welcome(self) -> None:
        self.content_stack.set_visible_child(self._welcome_page)

    def _show_weather(self) -> None:
        self.content_stack.set_visible_child(self._weather_page)

    def _open_search(self) -> None:
        self._show_welcome()
        self.welcome_entry.grab_focus()

    # ---- Recherche d'accueil : suggestions en cartes animées ------------
    def _on_welcome_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if self._search_source is not None:
            GLib.source_remove(self._search_source)
            self._search_source = None
        query = entry.get_text().strip()
        if len(query) < 2:
            self._clear_suggestions()
            return

        def fire() -> bool:
            self._search_source = None
            self._run_async(
                lambda: weather.search_city(query, 5),
                self._on_suggestions,
                "Recherche indisponible.",
            )
            return False

        self._search_source = GLib.timeout_add(350, fire)

    def _clear_suggestions(self) -> None:
        child = self.suggestion_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.suggestion_box.remove(child)
            child = nxt
        self._suggestion_places = []
        self.suggestion_box.set_visible(False)

    def _on_suggestions(self, results) -> None:
        self._clear_suggestions()
        if not results:
            self._welcome_hint.set_text("Aucun résultat pour cette ville.")
            return
        self._welcome_hint.set_text(
            "Commencez à taper pour rechercher une ville (Open-Meteo).")
        for place in results[:5]:
            self._suggestion_places.append(place)
            self._build_suggestion_row(place)
        self.suggestion_box.set_visible(True)

    def _build_suggestion_row(self, place: dict) -> None:
        # Carte intégrée sous la recherche (pas de popover : aucun cadre parasite)
        button = Gtk.Button(
            css_classes=["flat", "suggestion-card-btn"], hexpand=True)
        button.connect("clicked", lambda _b, p=place: self._on_suggestion_chosen(p))
        overlay = GtkOverlay()
        area = GtkDrawingArea()
        area.set_size_request(-1, 68)
        area.set_hexpand(True)
        area.set_valign(Gtk.Align.FILL)
        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=2,
            margin_start=16, margin_end=16, margin_top=12, margin_bottom=12,
            valign=Gtk.Align.CENTER, css_classes=["suggestion-card"],
        )
        name_label = Gtk.Label(label=place.get("name") or "Ville", xalign=0)
        name_label.set_css_classes(["suggestion-name"])
        subtitle = ", ".join(
            part for part in (place.get("admin1") or "", place.get("country") or "")
            if part)
        sub_label = Gtk.Label(label=subtitle, xalign=0)
        sub_label.set_css_classes(["subtitle"])
        content.append(name_label)
        content.append(sub_label)
        overlay.set_child(area)
        overlay.add_overlay(content)
        button.set_child(overlay)
        self.suggestion_box.append(button)

        # Fond animé de la carte : météo réelle de la ville candidate.
        bg = AnimatedBackground(
            area,
            on_luminance=lambda light, box=content: _set_on_light(box, light),
        )

        def apply_weather(data, _bg=bg):
            current = (data or {}).get("current") or {}
            _bg.set_condition(weather_bg_key(
                current.get("weather_code", 3), bool(current.get("is_day", 1))))

        self._run_async(
            lambda p=place: weather.fetch_forecast(
                float(p["latitude"]), float(p["longitude"])),
            apply_weather,
            None,
        )

    def _on_suggestion_chosen(self, place: dict) -> None:
        self._clear_suggestions()
        self._add_place(place)

    def _add_place(self, place: dict) -> None:
        """Ajoute la ville à la liste latérale (sans doublon) et l'affiche."""
        normalized = {
            "name": place.get("name") or "Ma position",
            "country": place.get("country") or "",
            "latitude": float(place["latitude"]),
            "longitude": float(place["longitude"]),
        }
        for i, existing in enumerate(self.places):
            if (abs(existing["latitude"] - normalized["latitude"]) < 0.01
                    and abs(existing["longitude"] - normalized["longitude"]) < 0.01):
                self.current_index = i
                break
        else:
            self.places.append(normalized)
            self.current_index = len(self.places) - 1
            self._toast(f"Ville ajoutée : {normalized['name']}")
        self._persist_places()
        self._render_city_list()
        self._show_weather()
        self.data = None
        self.refresh()

    # ---- Villes (barre latérale) ---------------------------------------
    def _persist_places(self) -> None:
        self.cfg["places"] = self.places
        self.cfg["current_index"] = self.current_index
        self.cfg.update(self.place)  # compat anciens réglages
        save_config(self.cfg)

    def _render_city_list(self) -> None:
        # Lignes façon Réglages GNOME : lieu + sa météo, carte animée à côté.
        child = self.city_list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.city_list.remove(child)
            child = nxt
        rows = []
        for i, place in enumerate(self.places):
            row = Gtk.ListBoxRow()
            box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=12,
                margin_start=6, margin_end=6, margin_top=5, margin_bottom=5,
            )
            labels = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=1,
                valign=Gtk.Align.CENTER, hexpand=True,
            )
            name_label = Gtk.Label(
                label=place.get("name") or "Ma position", xalign=0,
                ellipsize=2,  # END
            )
            name_label.set_css_classes(["city-name"])
            sub_label = Gtk.Label(label=place.get("country") or "", xalign=0)
            sub_label.set_css_classes(["dim-label"])
            labels.append(name_label)
            labels.append(sub_label)

            # Mini-carte météo animée de ce lieu, à côté du nom
            overlay = Gtk.Overlay(
                valign=Gtk.Align.CENTER, css_classes=["city-weather-card"])
            area = Gtk.DrawingArea()
            area.set_size_request(78, 46)
            area.set_valign(Gtk.Align.CENTER)
            emoji = Gtk.Label(
                label="☁️", halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            emoji.set_css_classes(["city-card-emoji"])
            overlay.set_child(area)
            overlay.add_overlay(emoji)

            remove_btn = Gtk.Button(
                icon_name="user-trash-symbolic",
                tooltip_text="Retirer la ville",
                valign=Gtk.Align.CENTER,
                css_classes=["flat"],
            )
            remove_btn.connect("clicked", lambda _b, idx=i: self._remove_city(idx))
            box.append(labels)
            box.append(overlay)
            box.append(remove_btn)
            row.set_child(box)
            self.city_list.append(row)
            rows.append(row)

            bg = AnimatedBackground(area)

            def apply_weather(data, _bg=bg, _emoji=emoji, _sub=sub_label):
                current = (data or {}).get("current") or {}
                code = current.get("weather_code", 3)
                is_day = bool(current.get("is_day", 1))
                _bg.set_condition(weather_bg_key(code, is_day))
                _emoji.set_text(weather.weather_icon(code, is_day))
                temp = weather.format_temp(current.get("temperature_2m"), self.unit)
                _sub.set_text(f"{temp} • {weather.weather_label(code)}")

            self._run_async(
                lambda p=place: weather.fetch_forecast(
                    float(p["latitude"]), float(p["longitude"])),
                apply_weather,
                None,
            )
        if rows and 0 <= self.current_index < len(rows):
            self.city_list.select_row(rows[self.current_index])

    def _on_city_row_activated(self, _list, row) -> None:
        index = row.get_index()
        if 0 <= index < len(self.places) and index != self.current_index:
            self._select_city(index)

    def _select_city(self, index: int) -> None:
        self.current_index = index
        self._persist_places()
        self._render_city_list()
        self._show_weather()
        self.data = None
        self.refresh()

    def _remove_city(self, index: int) -> None:
        if len(self.places) <= 1:
            self._toast("Impossible de retirer la seule ville.")
            return
        removed = self.places.pop(index)
        if index < self.current_index:
            self.current_index -= 1
        elif index == self.current_index:
            self.current_index = min(index, len(self.places) - 1)
        self._persist_places()
        self._render_city_list()
        self._toast(f"Ville retirée : {removed.get('name', '')}")
        self.data = None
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
    def _run_async(self, fn, on_done, error_msg=None):
        def worker():
            try:
                result = fn()
            except Exception as exc:  # réseau/API
                if error_msg:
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
        self.temp_label.set_text(str(temp) if temp is not None else "—")
        self.unit_label.set_text("°F" if self.unit == "f" else "°C")
        self.feels_label.set_text(
            f"Ressenti {weather.format_temp(current.get('apparent_temperature'), self.unit)}")
        tmax = (daily.get("temperature_2m_max") or [None])[0]
        tmin = (daily.get("temperature_2m_min") or [None])[0]
        self.daynight_label.set_text(
            f"Jour: {weather.format_temp(tmax, self.unit)} • "
            f"Nuit: {weather.format_temp(tmin, self.unit)}")
        self._set_weather_background(code, is_day)

        warning = weather.warning_for(current.get("temperature_2m"))
        self.warning_box.set_visible(bool(warning))
        if warning:
            self.warning_label.set_text(warning)

        self._render_daily(daily)
        self._render_hourly(hourly)
        self._render_details(current)

    def _apply_css_classes(self) -> None:
        """Classes CSS posées en Python (aucune dans le fichier .ui)."""
        mapping = [
            (self.city_label, ["title"]),
            (self.updated_label, ["hero-updated"]),
            (self.condition_label, ["hero-condition"]),
            (self.temp_label, ["temp-big"]),
            (self.unit_label, ["temp-unit"]),
            (self.feels_label, ["hero-sub"]),
            (self.daynight_label, ["hero-sub"]),
            (self.warning_box, ["warning"]),
            (self.hourly_card, ["forecast-card"]),
            (self.daily_card, ["forecast-card"]),
            (self.hourly_title, ["card-title"]),
            (self.daily_title, ["card-title"]),
            (self._details_title, ["section-on-bg"]),
            (self._footer_label, ["footer-on-bg"]),
            (self._sidebar_title, ["title"]),
            (self.city_list, ["navigation-sidebar"]),
            (self._welcome_title, ["welcome-title"]),
            (self._welcome_sub, ["welcome-sub"]),
            (self.welcome_entry, ["welcome-search"]),
            (self._welcome_hint, ["welcome-hint"]),
            (self._content_header, ["content-header"]),
        ]
        for widget, classes in mapping:
            if widget is not None:
                widget.set_css_classes(classes)

    def _setup_dark(self) -> None:
        """Bascule la classe CSS "dark" selon libadwaita (remplace les media queries)."""
        manager = Adw.StyleManager.get_default()

        def apply_dark(*_args) -> None:
            if manager.get_dark():
                self.window.add_css_class("dark")
            else:
                self.window.remove_css_class("dark")

        manager.connect("notify::dark", apply_dark)
        apply_dark()

    def _set_weather_background(self, code: int, is_day: bool) -> None:
        """Choisit la palette/effets du fond animé selon la météo actuelle."""
        self.bg.set_condition(weather_bg_key(code, is_day))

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
        items = weather.upcoming_hours(hourly, limit=24)
        values: list[int] = []
        for item in items:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            box.set_size_request(64, -1)
            box.append(self._label(item["time"].strftime("%H:%M"), "hour-time", align_center=True))
            box.append(self._label(weather.weather_icon(item["code"] or 3, item["is_day"]),
                                   "hour-icon", align_center=True))
            self.hourly_box.append(box)
            raw = item["wind"] if self.metric == "vent" else item["temperature"]
            if self.metric == "vent":
                values.append(round(raw) if raw is not None else 0)
            else:
                disp = weather.to_display_temp(raw, self.unit)
                values.append(disp if disp is not None else 0)
        # Graphique continu sous les colonnes (mêmes centres x = i*64 + 32)
        self._chart_values = values
        self.hourly_chart.set_size_request(max(64, len(items) * 64), 118)
        self.hourly_chart.queue_draw()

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

        def draw(_area, cr, width, height, _data):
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

    def _draw_hourly_chart(self, area, cr, width, height, data) -> None:
        """Courbe horaire continue façon capture : ligne cyan lissée,
        remplissage dégradé dessous, températures sous chaque point."""
        values = self._chart_values
        if len(values) < 2 or width <= 0 or height <= 0:
            return
        top_pad, bottom_pad = 14.0, 30.0
        vmin = min(values) - 1.0
        vmax = max(values) + 1.0
        span = (vmax - vmin) or 1.0
        step = width / len(values)
        points = []
        for i, v in enumerate(values):
            x = step * i + step / 2
            y = top_pad + (1.0 - (v - vmin) / span) * (height - top_pad - bottom_pad)
            points.append((x, y))

        def trace_curve() -> None:
            cr.move_to(*points[0])
            for i in range(len(points) - 1):
                p0 = points[i - 1] if i > 0 else points[i]
                p1 = points[i]
                p2 = points[i + 1]
                p3 = points[i + 2] if i + 2 < len(points) else p2
                c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
                c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
                cr.curve_to(c1[0], c1[1], c2[0], c2[1], p2[0], p2[1])

        # Remplissage dégradé sous la courbe
        bottom = height - bottom_pad + 4
        cr.new_path()
        trace_curve()
        cr.line_to(points[-1][0], bottom)
        cr.line_to(points[0][0], bottom)
        cr.close_path()
        fill = cr.create_linear_pattern(0, top_pad, 0, bottom)
        fill.add_color_stop_rgba(0.0, 0.13, 0.71, 0.94, 0.32)
        fill.add_color_stop_rgba(1.0, 0.13, 0.71, 0.94, 0.0)
        cr.set_source(fill)
        cr.fill()

        # Lignes verticales de grille, très discrètes
        cr.set_line_width(1.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.07)
        cr.new_path()
        for x, y in points:
            cr.move_to(x, y + 8)
            cr.line_to(x, bottom)
        cr.stroke()

        # Courbe
        cr.new_path()
        trace_curve()
        cr.set_line_width(3.0)
        cr.set_line_cap(1)   # ROUND
        cr.set_line_join(1)  # ROUND
        cr.set_source_rgba(0.15, 0.75, 0.95, 1.0)
        cr.stroke()

        # Températures sous les points
        cr.select_font_face("Sans", 0, 1)  # NORMAL, BOLD
        cr.set_font_size(12)
        cr.set_source_rgba(0.92, 0.95, 1.0, 0.95)
        for (x, _y), v in zip(points, values):
            label = f"{v}°"
            ext = cr.text_extents(label)
            cr.move_to(x - ext.width / 2, height - 10)
            cr.show_text(label)

    def _toast(self, text: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast.new(text))

    def present(self) -> None:
        self.window.present()
        self.refresh()


class GnomyApplication(Adw.Application):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._window: GnomyWindow | None = None

    def do_activate(self) -> None:
        if self._window is None:
            self._window = GnomyWindow(self)
            self._window.present()
        else:
            self._window.window.present()


def main() -> int:
    app = GnomyApplication(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
