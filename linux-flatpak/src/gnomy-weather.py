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
        # Premiere recherche : ecran d'accueil plein cadre, sidebar masquee.
        # Les configurations existantes (deja des villes) sont considérées
        # comme migrees : l'accueil ne se montre qu'une seule fois.
        self._onboarded = bool(self.cfg.get("onboarded", "places" in self.cfg))

        builder = Gtk.Builder.new_from_file(str(find_resource("main_window.ui")))
        self.window: Adw.ApplicationWindow = builder.get_object("window")
        self.window.set_application(app)
        self.toast_overlay: Adw.ToastOverlay = builder.get_object("toast_overlay")
        self.bg_area = builder.get_object("bg_area")
        self.cond_row = builder.get_object("cond_row")
        self.current_icon = builder.get_object("current_icon")
        self.temp_value = builder.get_object("temp_value")
        self.feels_value = builder.get_object("feels_value")
        self.daynight_value = builder.get_object("daynight_value")
        self.warning_banner = builder.get_object("warning_banner")
        self.detail_wind = builder.get_object("detail_wind")
        self.detail_humidity = builder.get_object("detail_humidity")
        self.detail_pressure = builder.get_object("detail_pressure")
        self.detail_uv = builder.get_object("detail_uv")
        self.detail_clouds = builder.get_object("detail_clouds")
        self.detail_precip = builder.get_object("detail_precip")
        self.city_label = builder.get_object("city_label")
        self.daily_box = builder.get_object("daily_box")
        self.daily_chips = builder.get_object("daily_chips")
        self.hourly_box = builder.get_object("hourly_box")
        self.hourly_chips = builder.get_object("hourly_chips")
        self.hourly_chart = builder.get_object("hourly_chart")
        self.content_stack = builder.get_object("content_stack")
        self._welcome_page = builder.get_object("welcome_page")
        self.welcome_bg_area = builder.get_object("welcome_bg")
        self.welcome_box = builder.get_object("welcome_box")
        self._welcome_title = builder.get_object("welcome_title")
        self.split_view = builder.get_object("split_view")
        # La page météo du GtkStack est l'overlay (fond + contenu), pas la GtkBox interne
        self._weather_page = builder.get_object("bg_overlay")
        self.welcome_entry = builder.get_object("welcome_entry")
        self._welcome_hint = builder.get_object("welcome_hint")
        self.suggestion_box = builder.get_object("suggestion_box")
        self.btn_search = builder.get_object("btn_search_sidebar")
        self.city_list = builder.get_object("city_list")
        self._sidebar_title = builder.get_object("sidebar_title")
        self.btn_refresh = builder.get_object("btn_refresh")
        self.btn_menu = builder.get_object("btn_menu")

        self._load_css()
        self._setup_chips()
        self._setup_buttons()
        self._setup_menu()
        self.welcome_entry.connect("search-changed", self._on_welcome_search_changed)
        self._search_source = None
        self._suggestion_places: list[dict] = []

        self.city_list.connect("row-activated", self._on_city_row_activated)
        self._apply_css_classes()
        self._render_city_list()
        self._setup_dark()
        self._chart_values: list[int] = []
        self._has_warning = False
        self.hourly_chart.set_draw_func(self._draw_hourly_chart, None)
        self.bg = AnimatedBackground(self.bg_area)
        self.welcome_bg = AnimatedBackground(
            self.welcome_bg_area,
            on_luminance=lambda light: _set_on_light(self.welcome_box, light),
        )
        self._welcome_cycle_index = 0
        GLib.timeout_add(4000, self._cycle_welcome_bg)
        self.split_view.set_collapsed(not self._onboarded)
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
        self.btn_search.connect("clicked", lambda *_: self._open_search())

    # ---- Navigation accueil / météo ------------------------------------
    def _update_header_title(self) -> None:
        if not self._onboarded and self.content_stack.get_visible_child() is self._welcome_page:
            self.city_label.set_text("Gnomy Weather")
        else:
            self.city_label.set_text(self.place.get("name") or "Ma position")

    def _cycle_welcome_bg(self) -> bool:
        """Première recherche : toutes les conditions en boucle, fondu doux."""
        if (not self._onboarded
                and self.content_stack.get_visible_child() is self._welcome_page):
            keys = ["clear", "partly", "cloud", "fog", "rain", "snow", "storm", "night"]
            self.welcome_bg.set_condition(keys[self._welcome_cycle_index % len(keys)])
            self._welcome_cycle_index += 1
        return True

    def _show_welcome(self) -> None:
        self.warning_banner.set_revealed(False)
        self.content_stack.set_visible_child(self._welcome_page)
        self._update_header_title()

    def _show_weather(self) -> None:
        self.content_stack.set_visible_child(self._weather_page)
        self._update_header_title()
        self.warning_banner.set_revealed(self._has_warning)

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
        row = Adw.ActionRow.new()
        row.set_title(place.get("name") or "Ville")
        subtitle = ", ".join(
            part for part in (place.get("admin1") or "", place.get("country") or "")
            if part)
        row.set_subtitle(subtitle)
        icon = Gtk.Image.new_from_icon_name("go-next-symbolic")
        icon.set_valign(Gtk.Align.CENTER)
        row.add_suffix(icon)
        row.connect("activated", lambda _r, p=place: self._on_suggestion_chosen(p))
        self.suggestion_list.append(row)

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
        if not self._onboarded:
            self._onboarded = True
            self.cfg["onboarded"] = True
            self.split_view.set_collapsed(False)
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
        # Lignes facon Reglages : icone meteo du lieu, nom, temperature.
        child = self.city_list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.city_list.remove(child)
            child = nxt
        rows = []
        for i, place in enumerate(self.places):
            row = Adw.ActionRow.new()
            row.set_title(place.get("name") or "Ma position")
            row.set_subtitle(place.get("country") or "")
            # Mini-carte météo animée de ce lieu, à côté du nom (suffixe)
            overlay = Gtk.Overlay(
                valign=Gtk.Align.CENTER, css_classes=["city-weather-card"])
            area = Gtk.DrawingArea()
            area.set_size_request(78, 46)
            area.set_valign(Gtk.Align.CENTER)
            icon = Gtk.Image.new_from_icon_name("weather-few-clouds-symbolic")
            icon.set_pixel_size(22)
            icon.set_halign(Gtk.Align.CENTER)
            icon.set_valign(Gtk.Align.CENTER)
            icon.set_css_classes(["city-card-icon"])
            overlay.set_child(area)
            overlay.add_overlay(icon)
            row.add_suffix(overlay)
            remove_btn = Gtk.Button(
                icon_name="user-trash-symbolic",
                tooltip_text="Retirer la ville",
                valign=Gtk.Align.CENTER,
                css_classes=["flat"],
            )
            remove_btn.connect("clicked", lambda _b, idx=i: self._remove_city(idx))
            row.add_suffix(remove_btn)
            self.city_list.append(row)
            rows.append(row)

            bg = AnimatedBackground(area)

            def apply_weather(data, _icon=icon, _row=row, _bg=bg):
                current = (data or {}).get("current") or {}
                code = current.get("weather_code", 3)
                is_day = bool(current.get("is_day", 1))
                _icon.set_from_icon_name(weather.weather_icon_name(code, is_day))
                _bg.set_condition(weather_bg_key(code, is_day))
                temp = weather.format_temp(current.get("temperature_2m"), self.unit)
                _row.set_subtitle(f"{temp} • {weather.weather_label(code)}")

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

    def _apply_css_classes(self) -> None:
        """Classes CSS posées en Python (aucune dans le fichier .ui)."""
        mapping = [
            (self.city_label, ["title"]),
            (self._sidebar_title, ["title"]),
            (self.city_list, ["navigation-sidebar"]),
            (self.suggestion_list, ["boxed-list"]),
            (self.temp_value, ["title-1", "temperature-value"]),
            (self._welcome_hint, ["welcome-hint"]),
            (self._welcome_title, ["welcome-title"]),
            (self.welcome_entry, ["welcome-search"]),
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

        self._update_header_title()

        code = current.get("weather_code", 3)
        is_day = bool(current.get("is_day", 1))
        self.current_icon.set_icon_name(weather.weather_icon_name(code, is_day))
        self.cond_row.set_title(
            weather.weather_label(code) + ("" if is_day else " (nuit)"))
        feels = weather.format_temp(current.get("apparent_temperature"), self.unit)
        self.cond_row.set_subtitle(f"Ressenti {feels}")
        self.temp_value.set_text(weather.format_temp(current.get("temperature_2m"), self.unit))
        self.feels_value.set_text(feels)
        tmax = (daily.get("temperature_2m_max") or [None])[0]
        tmin = (daily.get("temperature_2m_min") or [None])[0]
        self.daynight_value.set_text(
            f"{weather.format_temp(tmax, self.unit)} / {weather.format_temp(tmin, self.unit)}")
        self.bg.set_condition(weather_bg_key(code, is_day))

        warning = weather.warning_for(current.get("temperature_2m"))
        self._has_warning = bool(warning)
        self.warning_banner.set_title(warning or "")
        self.warning_banner.set_revealed(bool(warning))

        self._render_daily(daily)
        self._render_hourly(hourly)
        self._render_details(current)

    # ---- Chips Conditions / Air / Vent (boutons pilules natifs) ----------
    def _setup_chips(self) -> None:
        self._chip_buttons: dict[int, dict[str, Gtk.ToggleButton]] = {}
        for container in (self.daily_chips, self.hourly_chips):
            group = None
            buttons: dict[str, Gtk.ToggleButton] = {}
            for label, metric in (("Conditions", "conditions"),
                                  ("Qualité de l'air", "air"),
                                  ("Vent", "vent")):
                btn = Gtk.ToggleButton(label=label)
                btn.set_css_classes(["pill"])
                if group is None:
                    btn.set_active(True)
                    group = btn
                else:
                    btn.set_group(group)
                btn.connect("toggled", self._on_chip_toggled, metric)
                buttons[metric] = btn
                container.append(btn)
            self._chip_buttons[id(container)] = buttons

    def _on_chip_toggled(self, btn: Gtk.ToggleButton, metric: str) -> None:
        if not btn.get_active():
            return
        if metric == "air":
            self._toast("Qualité de l'air : bientôt (API dédiée Open-Meteo).")
            btn.set_active(False)
            for buttons in self._chip_buttons.values():
                buttons["conditions"].set_active(True)
            return
        self.metric = metric
        self.render()

    def _metric_value(self, day: dict, i: int) -> tuple[str, float | None, float | None]:
        """Retourne (texte principal, valeur max, valeur min) selon le chip actif."""
        if self.metric == "vent":
            wind = (day.get("wind_speed_10m_max") or [None] * 99)[i]
            return weather.format_wind(wind, self.unit), wind, None
        hi = (day.get("temperature_2m_max") or [None] * 99)[i]
        lo = (day.get("temperature_2m_min") or [None] * 99)[i]
        return weather.format_temp(hi, self.unit), hi, lo

    @staticmethod
    def _weather_image(code, is_day, size: int = 24) -> Gtk.Image:
        image = Gtk.Image.new_from_icon_name(weather.weather_icon_name(code, is_day))
        image.set_pixel_size(size)
        image.set_halign(Gtk.Align.CENTER)
        return image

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
            box.append(self._weather_image(codes[i] if i < len(codes) else 3, True))
            box.append(self._label(label, "day-temp", align_center=True))
            box.append(self._sparkline(hi, lo))
            prob = probs[i] if i < len(probs) and probs[i] is not None else 0
            box.append(self._label(f"{prob}%", "day-precip", align_center=True))
            box.append(self._weather_image(codes[i] if i < len(codes) else 3, False, 18))
            self.daily_box.append(box)

    def _render_hourly(self, hourly: dict) -> None:
        self._clear(self.hourly_box)
        items = weather.upcoming_hours(hourly, limit=24)
        values: list[int] = []
        for item in items:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            box.set_size_request(64, -1)
            box.append(self._label(item["time"].strftime("%H:%M"), "hour-time", align_center=True))
            box.append(self._weather_image(item["code"] or 3, item["is_day"], 22))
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
        self.detail_wind.set_text(
            f"{weather.format_wind(current.get('wind_speed_10m'), self.unit)} · "
            f"de {weather.wind_direction(current.get('wind_direction_10m'))}")
        self.detail_humidity.set_text(f"{current.get('relative_humidity_2m', '—')}%")
        pressure = current.get("pressure_msl")
        self.detail_pressure.set_text(
            f"{round(pressure)} hPa" if pressure is not None else "—")
        uv = current.get("uv_index")
        self.detail_uv.set_text(f"{round(uv)}" if uv is not None else "—")
        self.detail_clouds.set_text(f"{current.get('cloud_cover', '—')}%")
        self.detail_precip.set_text(f"{current.get('precipitation', '—')} mm")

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

    def _theme_rgba(self, area, name: str, fallback):
        try:
            ok, color = area.get_style_context().lookup_color(name)
            if ok:
                return (color.red, color.green, color.blue)
        except Exception:
            pass
        return fallback

    def _accent_rgba(self, area):
        return self._theme_rgba(area, "accent_color", (0.13, 0.71, 0.94))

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
            cr.set_source_rgba(*self._accent_rgba(_area), 0.9)
            x, y = point(value, 8)
            cr.move_to(x, y)
            if value2 is not None:
                x2, y2 = point(value2, width - 16)
                cr.line_to(x2, y2)
            cr.stroke()
            cr.set_source_rgba(*self._accent_rgba(_area), 0.45)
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
        ar, ag, ab = self._accent_rgba(area)
        fill.add_color_stop_rgba(0.0, ar, ag, ab, 0.32)
        fill.add_color_stop_rgba(1.0, ar, ag, ab, 0.0)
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
        cr.set_source_rgba(ar, ag, ab, 1.0)
        cr.stroke()

        # Températures sous les points
        cr.select_font_face("Sans", 0, 1)  # NORMAL, BOLD
        cr.set_font_size(12)
        fr, fg, fb = self._theme_rgba(area, "window_fg_color", (0.2, 0.2, 0.2))
        cr.set_source_rgba(fr, fg, fb, 0.95)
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
