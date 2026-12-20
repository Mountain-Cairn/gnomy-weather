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
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

# weather.py vit à côté de ce script (dev) ou dans /app/bin (Flatpak)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cairo  # noqa: E402
import gi
gi.require_foreign("cairo")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

# WebKitGTK : GTK4 utilise WebKit 6.0 (pas WebKit2 4.0 qui est GTK3).
_webkit_ns = None
try:
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit as _webkit_ns  # noqa: E402
except Exception:
    try:
        gi.require_version("WebKit2", "4.1")
        from gi.repository import WebKit2 as _webkit_ns  # noqa: E402
    except Exception:
        _webkit_ns = None

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

import weather  # noqa: E402
from background import AnimatedBackground, _set_on_light, weather_bg_key  # noqa: E402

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


def weather_icon_path(code: int, is_day: bool = True):
    """Chemin d'une icône couleur du pack par défaut de Breezy Weather."""
    name = weather.weather_icon_file(code, is_day)
    for directory in resource_dirs():
        candidate = directory / "icons" / name
        if candidate.exists():
            return str(candidate)
    return None


def _set_weather_image(image: Gtk.Image, code: int, is_day: bool) -> None:
    path = weather_icon_path(code, is_day)
    if path is not None:
        image.set_from_file(path)
    else:
        image.set_from_icon_name(weather.weather_icon_name(code, is_day))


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


class GnomyWindow:
    def __init__(self, app: Adw.Application):
        self.app = app
        self.cfg = load_config()
        self.unit = self.cfg.get("unit", "c")
        _saved_metric = self.cfg.get("metric", "conditions")
        self.metric = _saved_metric if _saved_metric in ("conditions", "vent", "air") else "conditions"
        self._air_by_time: dict = {}
        self._air_daily_max: list = []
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
        self.hero_icon = builder.get_object("hero_icon")
        self.hero_temp = builder.get_object("hero_temp")
        self.hero_condition = builder.get_object("hero_condition")
        self.hero_sub = builder.get_object("hero_sub")
        self.hero_updated = builder.get_object("hero_updated")
        self._hero_box = builder.get_object("hero_box")
        self.load_spinner = builder.get_object("load_spinner")
        self._error_page = builder.get_object("error_page")
        self.btn_retry = builder.get_object("btn_retry")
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
        self.welcome_logo = builder.get_object("welcome_logo")
        self.welcome_logo.set_filename(str(find_resource("welcome-logo.svg")))
        self.welcome_logo.update_property(
            [Gtk.AccessibleProperty.LABEL],
            ["Gnomy"]
        )
        self.split_view = builder.get_object("split_view")
        self.sidebar_page = builder.get_object("sidebar_page")
        # La page météo du GtkStack est la GtkBox weather_page (fond au niveau page)
        self._weather_page = builder.get_object("weather_page")
        self.page_overlay = builder.get_object("page_overlay")
        self.welcome_entry = builder.get_object("welcome_entry")
        self._welcome_hint = builder.get_object("welcome_hint")
        self.suggestion_box = builder.get_object("suggestion_box")
        self.suggestion_list = builder.get_object("suggestion_list")
        self.btn_search = builder.get_object("btn_search_sidebar")
        self.city_list = builder.get_object("city_list")
        self._sidebar_title = builder.get_object("sidebar_title")
        self.btn_refresh = builder.get_object("btn_refresh")
        self.btn_close = builder.get_object("btn_close")  # peut être absent (bouton fenêtre officiel)
        self._content_header = builder.get_object("content_header")
        self.btn_menu = builder.get_object("btn_menu")
        self.btn_menu_content = builder.get_object("btn_menu_content")
        self.btn_route_sidebar = builder.get_object("btn_route_sidebar")
        self.btn_previsions_sidebar = builder.get_object("btn_previsions_sidebar")
        self._route_page = builder.get_object("route_page")
        self.route_start_entry = builder.get_object("route_start_entry")
        self.route_end_entry = builder.get_object("route_end_entry")
        self.route_departure_time_entry = builder.get_object("route_departure_time_entry")
        self.route_arrival_time_entry = builder.get_object("route_arrival_time_entry")
        self.btn_route_calc = builder.get_object("btn_route_calc")
        self.route_map_placeholder = builder.get_object("route_map_placeholder")
        self.route_weather_list = builder.get_object("route_weather_list")
        self.btn_map_zoom_in = builder.get_object("btn_map_zoom_in")
        self.btn_map_zoom_out = builder.get_object("btn_map_zoom_out")
        self.btn_map_search = builder.get_object("btn_map_search")
        self._route_map_ready = False
        self.route_map = None
        if _webkit_ns is not None and self.route_map_placeholder is not None:
            try:
                self.route_map = _webkit_ns.WebView()
                self.route_map.set_hexpand(True)
                self.route_map.set_vexpand(True)
                self.route_map_placeholder.append(self.route_map)
                self.route_map.connect("load-changed", self._on_route_map_load_changed)
                self.route_map.load_uri("file://" + str(find_resource("route_map.html")))
            except Exception as exc:  # noqa: BLE001
                print(f"[gnomy-weather] Carte indisponible : {exc}", file=sys.stderr)
                self.route_map = None
                self._route_map_ready = False
        else:
            if self.route_map_placeholder is not None:
                lbl = Gtk.Label(label="Carte indisponible (WebKitGTK manquant).")
                lbl.set_wrap(True)
                lbl.add_css_class("dim-label")
                self.route_map_placeholder.append(lbl)

        self._load_css()
        self._setup_chips()
        self._setup_buttons()
        self._setup_menu()
        self.welcome_entry.connect("search-changed", self._on_welcome_search_changed)
        self._search_source = None
        self._suggestion_places: list[dict] = []

        self.city_list.connect("row-activated", self._on_city_row_activated)
        self._apply_css_classes()
        for _cid in ("wind", "humidity", "pressure", "uv", "clouds", "precip"):
            _card = builder.get_object(f"detail_card_{_cid}")
            if _card is not None:
                _card.set_css_classes(["card"])
            _title = builder.get_object(f"detail_card_{_cid}_title")
            if _title is not None:
                _title.set_css_classes(["dim-label", "caption"])
        self._render_city_list()
        self._setup_dark()
        self._chart_values: list[int] = []
        self._has_warning = False
        self.hourly_chart.set_draw_func(self._draw_hourly_chart, None)
        self.bg = AnimatedBackground(
            self.bg_area,
            on_luminance=lambda light: _set_on_light(self.page_overlay, light),
        )
        self.welcome_bg = AnimatedBackground(
            self.welcome_bg_area,
            on_luminance=lambda light: _set_on_light(self.welcome_box, light),
        )
        self._welcome_cycle_index = 0
        GLib.timeout_add(4000, self._cycle_welcome_bg)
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
        if self.btn_menu is not None:
            self.btn_menu.set_menu_model(menu)
        if getattr(self, "btn_menu_content", None) is not None:
            self.btn_menu_content.set_menu_model(menu)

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
        # Raccourcis clavier
        self.app.set_accels_for_action("app.refresh", ["<Primary>r", "F5"])
        self.app.set_accels_for_action("app.search", ["<Primary>f"])
        self.app.set_accels_for_action("app.quit", ["<Primary>q", "<Primary>w"])
        self.app.set_accels_for_action("app.toggle-unit", ["<Primary>u"])

    def _toggle_unit(self, *_args) -> None:
        self.unit = "f" if self.unit == "c" else "c"
        self.cfg["unit"] = self.unit
        save_config(self.cfg)
        self.render()
        self._render_city_list()  # les temperatures de la sidebar suivent l'unite

    def _toggle_theme(self, *_args) -> None:
        manager = Adw.StyleManager.get_default()
        current = manager.get_color_scheme()
        # FORCE_LIGHT=2 / FORCE_DARK=3 (AdwColorScheme)
        manager.set_color_scheme(
            Adw.ColorScheme.FORCE_LIGHT
            if current == Adw.ColorScheme.FORCE_DARK
            else Adw.ColorScheme.FORCE_DARK
        )

    def _read_version(self) -> str:
        """Version lue dans les metadonnees AppStream, repli 1.2.9."""
        import re as _re
        candidates = [
            Path("/app/share/metainfo/org.gnomyweather.GnomyWeather.metainfo.xml"),
            Path(__file__).resolve().parent.parent / "org.gnomyweather.GnomyWeather.metainfo.xml",
            Path.cwd() / "linux-flatpak/org.gnomyweather.GnomyWeather.metainfo.xml",
        ]
        for candidate in candidates:
            try:
                match = _re.search(r'<release version="([^"]+)"', candidate.read_text(encoding="utf-8"))
                if match:
                    return match.group(1)
            except Exception:
                continue
        return "1.2.9"

    def _about(self, *_args) -> None:
        dialog = Adw.AboutWindow(
            transient_for=self.window,
            application_name="Gnomy Weather",
            application_icon=APP_ID,
            developer_name="Gnomy Weather (portage Linux/Flatpak)",
            version=self._read_version(),
            license_type=Gtk.License.LGPL_3_0,
            comments="Météo Material You sous GTK4/libadwaita, données Open-Meteo.",
            modal=True,
        )
        dialog.present()

    # ---- boutons / recherche ------------------------------------------
    def _setup_buttons(self) -> None:
        self.btn_refresh.connect("clicked", lambda *_: self.refresh())
        if self.btn_close is not None:
            self.btn_close.connect("clicked", lambda *_: self.app.quit())
        self.btn_search.connect("clicked", lambda *_: self._open_search())
        self.btn_retry.connect(
            "clicked", lambda *_: (self._show_weather(), self.refresh()))
        if self.btn_route_sidebar is not None:
            self.btn_route_sidebar.connect("clicked", lambda *_: self._show_route())
        if self.btn_previsions_sidebar is not None:
            self.btn_previsions_sidebar.connect("clicked", lambda *_: self._show_welcome())
        if self.btn_route_calc is not None:
            self.btn_route_calc.connect("clicked", lambda *_: self._on_route_calc())
        if self.btn_map_zoom_in is not None:
            self.btn_map_zoom_in.connect("clicked", lambda *_: self._map_zoom_in())
        if self.btn_map_zoom_out is not None:
            self.btn_map_zoom_out.connect("clicked", lambda *_: self._map_zoom_out())
        if self.btn_map_search is not None:
            self.btn_map_search.connect("clicked", lambda *_: self._map_search())
        for btn, label in ((self.btn_refresh, "Actualiser"),
                           (self.btn_search, "Rechercher une ville"),
                           (self.btn_menu, "Menu"),
                           (getattr(self, "btn_menu_content", None), "Menu")):
            if btn is None:
                continue
            btn.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [label]
            )

    # ---- Navigation accueil / météo ------------------------------------
    def _update_header_title(self) -> None:
        if not self._onboarded and self.content_stack.get_visible_child() is self._welcome_page:
            self.city_label.set_text("GNOMY")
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
        self.sidebar_page.set_visible(False)
        self.split_view.set_show_content(True)
        self.split_view.set_collapsed(True)
        if self.btn_refresh is not None:
            self.btn_refresh.set_visible(False)
        if getattr(self, "btn_menu_content", None) is not None:
            self.btn_menu_content.set_visible(True)
        self._content_header.set_visible(True)
        self.content_stack.set_visible_child(self._welcome_page)
        self._update_sidebar_buttons_state()
        self._update_header_title()

    def _show_weather(self) -> None:
        self.sidebar_page.set_visible(True)
        self.split_view.set_show_content(False)
        self.split_view.set_collapsed(False)
        if self.btn_refresh is not None:
            self.btn_refresh.set_visible(True)
        if getattr(self, "btn_menu_content", None) is not None:
            self.btn_menu_content.set_visible(False)
        self._content_header.set_visible(True)
        self.content_stack.set_visible_child(self._weather_page)
        self._update_sidebar_buttons_state()
        self._update_header_title()
        self.warning_banner.set_revealed(self._has_warning)

    # ---- Navigation vers l'écran de routage --------------------------------
    def _show_route(self) -> None:
        """Affiche l'écran d'itinéraire avec météo le long du parcours."""
        self.sidebar_page.set_visible(True)
        self.split_view.set_show_content(False)
        self.split_view.set_collapsed(False)
        if self.btn_refresh is not None:
            self.btn_refresh.set_visible(False)
        if getattr(self, "btn_menu_content", None) is not None:
            self.btn_menu_content.set_visible(False)
        self._content_header.set_visible(False)
        self.content_stack.set_visible_child(self._route_page)
        try:
            self._update_header_title()
        except Exception:  # noqa: BLE001
            pass
        self._update_sidebar_buttons_state()

    def _update_sidebar_buttons_state(self) -> None:
        """Met à jour la classe CSS 'active' sur les boutons de la sidebar selon la page courante."""
        visible = self.content_stack.get_visible_child()
        is_welcome = visible is self._welcome_page
        is_weather = visible is self._weather_page
        is_route = visible is self._route_page

        if self.btn_previsions_sidebar is not None:
            active = is_welcome or is_weather
            if active:
                self.btn_previsions_sidebar.add_css_class("active")
            else:
                self.btn_previsions_sidebar.remove_css_class("active")
        if self.btn_route_sidebar is not None:
            active = is_route
            if active:
                self.btn_route_sidebar.add_css_class("active")
            else:
                self.btn_route_sidebar.remove_css_class("active")

    # ---- Routage OSMR -------------------------------------------------------
    def _on_route_calc(self) -> None:
        """Calcule l'itinéraire entre départ et arrivée via OSMR."""
        start = self.route_start_entry.get_text().strip()
        end = self.route_end_entry.get_text().strip()
        if not start or not end:
            self._toast("Veuillez indiquer un départ et une arrivée.")
            return

        def worker() -> None:
            try:
                c1 = self._geocode_place(start)
                c2 = self._geocode_place(end)
                if c1 is None or c2 is None:
                    GLib.idle_add(self._toast, "Impossible de géocoder l'un des lieux.")
                    return
                (lat1, lon1), (lat2, lon2) = c1, c2
                route = self._osrm_route(lon1, lat1, lon2, lat2)
                if not route:
                    GLib.idle_add(self._toast, "Aucun itinéraire trouvé.")
                    return
                GLib.idle_add(self._display_route, route, lat1, lon1, lat2, lon2)
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(self._toast, f"Erreur de routage : {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _geocode_place(self, query: str) -> tuple[float, float] | None:
        """Géocode un lieu via Open-Meteo (retourne (lat, lon) ou None)."""
        params = urllib.parse.urlencode({
            "name": query,
            "count": 1,
            "language": "fr",
            "format": "json",
        })
        url = f"https://geocoding-api.open-meteo.com/v1/search?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "gnomy-weather-linux/1.0"})
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
        results = data.get("results") or []
        if not results:
            return None
        r = results[0]
        return (float(r["latitude"]), float(r["longitude"]))

    def _osrm_route(self, lon1: float, lat1: float, lon2: float, lat2: float) -> dict | None:
        """Appelle l'API OSMR pour calculer un itinéraire voiture."""
        url = (
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{lon1},{lat1};{lon2},{lat2}"
            f"?overview=full&geometries=geojson&steps=true"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "gnomy-weather-linux/1.0"})
        with urllib.request.urlopen(req, timeout=15) as response:
            data = json.loads(response.read().decode())
        routes = data.get("routes") or []
        if not routes:
            return None
        return routes[0]

    def _on_route_map_load_changed(self, webview, event) -> None:
        """La carte Leaflet est chargée : on peut lui envoyer du JavaScript."""
        finished = None
        if _webkit_ns is not None:
            finished = getattr(getattr(_webkit_ns, "LoadEvent", None), "FINISHED", None)
        if finished is not None and event == finished:
            self._route_map_ready = True
        elif event == 3:  # FINISHED fallback
            self._route_map_ready = True

    def _run_route_js(self, script: str) -> None:
        """Exécute un fragment JavaScript sur la carte (feu et oublie)."""
        if self.route_map is None:
            return
        try:
            # WebKitGTK 6.0 (GTK4)
            if hasattr(self.route_map, "evaluate_javascript"):
                self.route_map.evaluate_javascript(script, len(script), None, None, None, None, None)
            # WebKit2 (GTK3 API)
            elif hasattr(self.route_map, "run_javascript"):
                self.route_map.run_javascript(script, None, None, None)
        except Exception:
            # Some bindings have different evaluate_javascript signatures
            try:
                self.route_map.evaluate_javascript(script, -1, None, None, None, None)
            except Exception:
                pass

    def _map_zoom_in(self) -> None:
        """Zoom avant sur la carte."""
        if self._route_map_ready and self.route_map is not None:
            self._run_route_js("map.zoomIn();")

    def _map_zoom_out(self) -> None:
        """Zoom arrière sur la carte."""
        if self._route_map_ready and self.route_map is not None:
            self._run_route_js("map.zoomOut();")

    def _map_search(self) -> None:
        """Recherche sur la carte : recentre sur le départ saisi."""
        if self._route_map_ready and self.route_map is not None:
            start = self.route_start_entry.get_text().strip() if self.route_start_entry else ""
            if start:
                self._run_route_js(f"searchAndFlyTo({start!r});")

    def _display_route(self, route: dict, lat1: float, lon1: float,
                       lat2: float, lon2: float) -> None:
        """Affiche l'itinéraire et la météo le long du tracé sur la carte OSM."""
        geometry = route.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        if not coords:
            return

        dist = route.get("distance", 0) / 1000.0
        dur = route.get("duration", 0) / 60.0
        self._toast(f"Itinéraire : {dist:.1f} km, environ {dur:.0f} min")

        # Données pour Leaflet (OSRM fournit [lon, lat], Leaflet attend [lat, lon])
        start = [lon1, lat1]
        end = [lon2, lat2]
        geojson = {"type": "LineString", "coordinates": coords}
        summary = {"distance": route.get("distance", 0), "duration": route.get("duration", 0)}

        script = (
            "window.gnomyRoute.clearRoute(); "
            f"window.gnomyRoute.setRoute({json.dumps(start)}, {json.dumps(end)}, "
            f"{json.dumps(geojson)}, {json.dumps(summary)});"
        )
        self._run_route_js(script)

        step = max(1, len(coords) // 8)
        sampled = coords[::step]
        if len(coords) > 1 and sampled[-1] != coords[-1]:
            sampled.append(coords[-1])

        def fetch_weather() -> None:
            rows = []
            for lon, lat in sampled:
                try:
                    weather_data = self._forecast_hourly(lat, lon)
                    rows.append((lat, lon, weather_data))
                except Exception:  # noqa: BLE001
                    rows.append((lat, lon, None))

            def update_ui() -> None:
                # GTK4: pas de foreach() sur ListBox, on itère manuellement.
                child = self.route_weather_list.get_first_child()
                while child is not None:
                    nxt = child.get_next_sibling()
                    self.route_weather_list.remove(child)
                    child = nxt
                for lat, lon, wdata in rows:
                    temp = wdata.get("temperature") if wdata else None
                    code = wdata.get("code") if wdata else None
                    # Marqueur météo sur la carte
                    js = (
                        f"window.gnomyRoute.addWeatherMarker({lat}, {lon}, "
                        f"{json.dumps(temp)}, {json.dumps(code)});"
                    )
                    self._run_route_js(js)

                    row = Adw.ActionRow()
                    row.set_title(f"{lat:.4f}, {lon:.4f}")
                    if wdata:
                        label = f"{temp:.1f}°C" if temp is not None else "–"
                        row.set_subtitle(f"Météo : {label} (code {code})")
                    else:
                        row.set_subtitle("Données indisponibles")
                    self.route_weather_list.append(row)

            GLib.idle_add(update_ui)

        threading.Thread(target=fetch_weather, daemon=True).start()

    def _forecast_hourly(self, lat: float, lon: float) -> dict | None:
        """Récupère la prévision météo horaire actuelle pour un point."""
        params = urllib.parse.urlencode({
            "latitude": lat,
            "longitude": lon,
            "hourly": "temperature_2m,weather_code",
            "forecast_hours": 1,
            "timezone": "auto",
        })
        url = f"https://api.open-meteo.com/v1/forecast?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "gnomy-weather-linux/1.0"})
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
        hourly = data.get("hourly") or {}
        times = hourly.get("time") or []
        temps = hourly.get("temperature_2m") or []
        codes = hourly.get("weather_code") or []
        if not times:
            return None
        return {
            "temperature": temps[0] if temps else None,
            "code": codes[0] if codes else None,
            "time": times[0],
        }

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
        child = self.suggestion_list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.suggestion_list.remove(child)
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
        row = Adw.ActionRow()
        row.set_title(place.get("name") or "Ville")
        subtitle = ", ".join(
            part for part in (place.get("admin1") or "", place.get("country") or "")
            if part)
        row.set_subtitle(subtitle)
        row.set_activatable(True)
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
            # Ligne entièrement remplie par le fond météo animé du lieu ;
            # le texte s'adapte a la luminosité de ce fond (on-light-bg).
            row = Gtk.ListBoxRow(css_classes=["city-row"])
            overlay = Gtk.Overlay()
            area = Gtk.DrawingArea()
            area.set_hexpand(True)
            area.set_vexpand(True)
            area.set_valign(Gtk.Align.FILL)
            area.set_size_request(-1, 64)
            content = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=12,
                margin_start=12, margin_end=8, margin_top=10, margin_bottom=10,
                css_classes=["city-row-content"],
            )
            icon = self._weather_image(2, True, 22)
            icon.set_pixel_size(22)
            icon.set_valign(Gtk.Align.CENTER)
            icon.set_css_classes(["city-card-icon"])
            labels = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=1,
                valign=Gtk.Align.CENTER, hexpand=True,
            )
            name_label = Gtk.Label(
                label=place.get("name") or "Ma position", xalign=0, ellipsize=2)
            name_label.set_css_classes(["city-name"])
            sub_label = Gtk.Label(label=place.get("country") or "", xalign=0, ellipsize=2)
            sub_label.set_css_classes(["dim-label"])
            labels.append(name_label)
            labels.append(sub_label)
            remove_btn = Gtk.Button(
                icon_name="user-trash-symbolic",
                tooltip_text="Retirer la ville",
                valign=Gtk.Align.CENTER,
                css_classes=["flat", "remove-btn"],
            )
            remove_btn.connect("clicked", lambda _b, idx=i: self._remove_city(idx))
            content.append(icon)
            content.append(labels)
            content.append(remove_btn)
            overlay.set_child(area)
            overlay.add_overlay(content)
            row.set_child(overlay)
            self.city_list.append(row)
            rows.append(row)

            bg = AnimatedBackground(
                area,
                on_luminance=lambda light, box=content: _set_on_light(box, light),
            )

            def apply_weather(data, _icon=icon, _sub=sub_label, _bg=bg):
                current = (data or {}).get("current") or {}
                code = current.get("weather_code", 3)
                is_day = bool(current.get("is_day", 1))
                _set_weather_image(_icon, code, is_day)
                _bg.set_condition(weather_bg_key(code, is_day))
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

    def _apply_css_classes(self) -> None:
        """Classes CSS posées en Python (aucune dans le fichier .ui)."""
        mapping = [
            (self.city_label, ["title"]),
            (self._content_header, ["content-header", "flat"]),
            (self._sidebar_title, ["title"]),
            (self.city_list, ["navigation-sidebar"]),
            (self.content_stack, ["transparent-background"]),
            (self._welcome_page, ["transparent-background"]),
            (self._route_page, ["transparent-background"]),
            (self.suggestion_list, ["boxed-list"]),
            (self.hero_temp, ["hero-temp"]),
            (self.hero_condition, ["hero-condition"]),
            (self.hero_sub, ["hero-sub"]),
            (self.hero_updated, ["hero-updated"]),
            (self.hero_icon, ["hero-icon"]),
            (self._welcome_hint, ["welcome-hint"]),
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
    def _run_async(self, fn, on_done, error_msg=None, on_error=None):
        def worker():
            try:
                result = fn()
            except Exception as exc:  # réseau/API
                if on_error is not None:
                    GLib.idle_add(on_error)
                elif error_msg:
                    GLib.idle_add(lambda: self._toast(f"{error_msg} ({exc})"))
                return
            GLib.idle_add(on_done, result)

        threading.Thread(target=worker, daemon=True).start()

    def refresh(self) -> None:
        place = dict(self.place)
        cached = self._load_cache(place)
        if cached is not None:
            self.data = cached
            self.render()
        self.load_spinner.set_visible(True)
        self.load_spinner.start()
        self._run_async(
            lambda: weather.fetch_forecast(place["latitude"], place["longitude"]),
            self._on_forecast_done,
            None,
            on_error=self._on_forecast_error,
        )

    def _on_forecast_done(self, data) -> None:
        self.load_spinner.stop()
        self.load_spinner.set_visible(False)
        self.data = data
        self._save_cache(self.place, data)
        self.render()

    def _on_forecast_error(self) -> None:
        self.load_spinner.stop()
        self.load_spinner.set_visible(False)
        if self.data:
            self._toast("Données météo indisponibles (affichage des dernières données).")
            return
        if not self._onboarded:
            return
        self.content_stack.set_visible_child(self._error_page)

    def _cache_path(self, place: dict) -> Path:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        key = f"{float(place['latitude']):.4f}_{float(place['longitude']):.4f}"
        return Path(base) / "gnomy-weather" / f"{key}.json"

    def _load_cache(self, place: dict):
        try:
            payload = json.loads(self._cache_path(place).read_text(encoding="utf-8"))
            return payload.get("data")
        except Exception:
            return None

    def _save_cache(self, place: dict, data) -> None:
        try:
            path = self._cache_path(place)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"data": data}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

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
        _set_weather_image(self.hero_icon, code, is_day)
        self.hero_condition.set_text(
            weather.weather_label(code) + ("" if is_day else " (nuit)"))
        feels = weather.format_temp(current.get("apparent_temperature"), self.unit)
        self.hero_temp.set_text(weather.format_temp(current.get("temperature_2m"), self.unit))
        tmax = (daily.get("temperature_2m_max") or [None])[0]
        tmin = (daily.get("temperature_2m_min") or [None])[0]
        self.hero_sub.set_text(
            f"Ressenti {feels} · "
            f"{weather.format_temp(tmax, self.unit)} / {weather.format_temp(tmin, self.unit)}")
        self.hero_updated.set_text(f"Mis à jour à {datetime.now():%H:%M}")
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
                    group = btn
                else:
                    btn.set_group(group)
                btn.connect("toggled", self._on_chip_toggled, metric)
                buttons[metric] = btn
                container.append(btn)
            self._chip_buttons[id(container)] = buttons
            buttons.get(self.metric, buttons["conditions"]).set_active(True)

    def _on_chip_toggled(self, btn: Gtk.ToggleButton, metric: str) -> None:
        if not btn.get_active():
            return
        self.metric = metric
        self.cfg["metric"] = metric
        save_config(self.cfg)
        if metric == "air":
            self._load_air_quality()
            return
        self.render()

    def _load_air_quality(self) -> None:
        place = dict(self.place)
        self._run_async(
            lambda: weather.fetch_air_quality(place["latitude"], place["longitude"]),
            self._on_air_done,
            None,
            on_error=self._on_air_error,
        )

    def _on_air_done(self, data) -> None:
        parsed = weather.parse_air_quality(data or {})
        self._air_by_time = parsed["by_time"]
        _daily = parsed["daily_max"]
        self._air_daily_max = [_daily.get(day) for day in (self.data or {}).get("daily", {}).get("time", [])]
        self.render()

    def _on_air_error(self) -> None:
        self._toast("Qualité de l'air indisponible.")
        self.metric = "conditions"
        self.cfg["metric"] = "conditions"
        save_config(self.cfg)
        for buttons in self._chip_buttons.values():
            buttons["conditions"].set_active(True)
        self.render()

    def _metric_value(self, day: dict, i: int) -> tuple[str, float | None, float | None]:
        """Retourne (texte principal, valeur max, valeur min) selon le chip actif."""
        if self.metric == "air":
            air = self._air_daily_max[i] if i < len(getattr(self, "_air_daily_max", [])) else None
            return (f"{round(air)} AQI" if air is not None else "—"), air, None
        if self.metric == "vent":
            wind = (day.get("wind_speed_10m_max") or [None] * 99)[i]
            return weather.format_wind(wind, self.unit), wind, None
        hi = (day.get("temperature_2m_max") or [None] * 99)[i]
        lo = (day.get("temperature_2m_min") or [None] * 99)[i]
        return weather.format_temp(hi, self.unit), hi, lo

    @staticmethod
    def _weather_image(code, is_day, size: int = 24) -> Gtk.Image:
        path = weather_icon_path(code, is_day)
        if path is not None:
            image = Gtk.Image.new_from_file(path)
        else:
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
            if self.metric == "air":
                air = getattr(self, "_air_by_time", {}).get(item["time"].strftime("%Y-%m-%dT%H:%M"))
                values.append(round(air) if air is not None else 0)
            elif self.metric == "vent":
                raw = item["wind"]
                values.append(round(raw) if raw is not None else 0)
            else:
                disp = weather.to_display_temp(item["temperature"], self.unit)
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
        fill = cairo.LinearGradient(0, top_pad, 0, bottom)
        ar, ag, ab = self._accent_rgba(area)
        fill.add_color_stop_rgba(0.0, ar, ag, ab, 0.32)
        fill.add_color_stop_rgba(1.0, ar, ag, ab, 0.0)
        cr.set_source(fill)
        cr.fill()

        # Lignes verticales de grille, très discrètes
        cr.set_line_width(1.0)
        fr, fg, fb = self._theme_rgba(area, "window_fg_color", (0.2, 0.2, 0.2))
        cr.set_source_rgba(fr, fg, fb, 0.10)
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
