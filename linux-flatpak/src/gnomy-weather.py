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
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

# weather.py vit à côté de ce script (dev) ou dans /app/bin (Flatpak)
# Dans l'AppImage, le lanceur est dans usr/bin/ et les ressources dans usr/lib/gnomy-weather/
_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here))
sys.path.insert(0, str(_here.parent / "lib" / "gnomy-weather"))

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

from gi.repository import Adw, Gio, Gdk, GLib, Gtk  # noqa: E402

import weather  # noqa: E402

# WebKitGTK : éviter le crash "Could not create default EGL display"
os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
os.environ.setdefault("WEBKIT_DISABLE_COMPOSITING_MODE", "1")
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
        # ---- Etat de comparaison (glisser une ville sur une autre) ----
        self.comparison_active: bool = False
        self.comparison_places: list[dict] = []  # max 2 villes
        self.comparison_tab: str = "previsions"  # onglet partagé par les deux villes
        self._drag_source_index: int | None = None
        self._day_detail_popover = None
        self._day_detail_area = None
        self._comparison_page = None
        self._comparison_panels: list[dict] = []
        # ---- Hover souris sur la carte OSM (bulle météo compacte) ----
        self._route_hover_popover = None
        self._route_hover_label = None
        self._last_hover_pos: tuple[float, float] | None = None
        self._last_hover_update: float = 0.0
        self._mouse_poll_timer: int | None = None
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
        self.daily_chart = builder.get_object("daily_chart")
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
        self.city_scrolled = builder.get_object("city_scrolled")
        self.route_box = builder.get_object("route_box")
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
        self.btn_route_close = builder.get_object("btn_route_close")
        self.sidebar_switch_box = builder.get_object("sidebar_switch_box")
        self.sidebar_search_box = builder.get_object("sidebar_search_box")
        self.sidebar_search_entry = builder.get_object("sidebar_search_entry")
        self.sidebar_search_results = builder.get_object("sidebar_search_results")
        self.sidebar_collapsed: bool = False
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

        # ---- Contrôleur de clic sur la carte : ajouter un point de passage --
        if self.route_map is not None:
            self._route_waypoints: list[tuple[float, float]] = []
            click_gesture = Gtk.GestureClick()
            click_gesture.set_button(0)  # tous les boutons
            click_gesture.connect("pressed", self._on_map_click)
            self.route_map.add_controller(click_gesture)

        # ---- Bulle météo compacte qui suit la souris sur la carte OSM -----
        # Pas d'écran météo qui supplante la carte : juste une bulle au survol.
        self.route_weather_panel = builder.get_object("route_weather_panel")
        if self.route_weather_panel is not None:
            self.route_weather_panel.set_visible(False)

        self._route_hover_popover = Gtk.Popover()
        self._route_hover_popover.add_css_class("route-hover-popover")
        self._route_hover_popover.set_parent(self.route_map_placeholder)
        self._route_hover_popover.set_position(Gtk.PositionType.TOP)
        self._route_hover_popover.set_visible(False)

        if self.route_map_placeholder is not None:
            motion = Gtk.EventControllerMotion()
            motion.connect("motion", self._on_map_motion)
            self.route_map_placeholder.add_controller(motion)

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
        self._daily_chart_values: list[float] = []
        self._daily_chart_mins: list[float] = []
        self._has_warning = False
        self.hourly_chart.set_draw_func(self._draw_hourly_chart, None)
        if self.daily_chart is not None:
            self.daily_chart.set_draw_func(self._draw_daily_chart, None)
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

        popover = Gtk.PopoverMenu()
        popover.set_menu_model(menu)
        popover.set_has_arrow(True)

        if self.btn_menu is not None:
            self.btn_menu.set_popover(popover)
        if getattr(self, "btn_menu_content", None) is not None:
            self.btn_menu_content.set_popover(popover)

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
            self.btn_previsions_sidebar.connect("clicked", lambda *_: self._show_previsions())
        if self.btn_route_calc is not None:
            self.btn_route_calc.connect("clicked", lambda *_: self._on_route_calc())
        if self.btn_route_close is not None:
            self.btn_route_close.connect("clicked", lambda *_: self.app.quit())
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
        self.sidebar_page.set_visible(True)
        self.split_view.set_show_content(True)
        self.split_view.set_collapsed(True)
        self.sidebar_collapsed = True
        # Accueil : ni villes ni itinéraire ni switcher dans la sidebar
        self.city_scrolled.set_visible(False)
        self.route_box.set_visible(False)
        self.sidebar_switch_box.set_visible(False)
        self._stop_mouse_poll()
        if self.btn_refresh is not None:
            self.btn_refresh.set_visible(False)
        if getattr(self, "btn_menu_content", None) is not None:
            self.btn_menu_content.set_visible(True)
        self._content_header.set_visible(True)
        self.content_stack.set_visible_child(self._welcome_page)
        self._update_sidebar_buttons_state()
        self._update_header_title()

    # ---- Navigation vers l'écran de prévisions (cartes villes) -----------
    def _show_previsions(self) -> None:
        """Affiche la sidebar villes + la page météo de la ville sélectionnée."""
        self.sidebar_page.set_visible(True)
        self.split_view.set_show_content(False)
        self.split_view.set_collapsed(False)
        self.sidebar_collapsed = False
        self.city_scrolled.set_visible(True)
        self.route_box.set_visible(False)
        self.sidebar_switch_box.set_visible(True)
        self._stop_mouse_poll()
        if self.btn_refresh is not None:
            self.btn_refresh.set_visible(True)
        if getattr(self, "btn_menu_content", None) is not None:
            self.btn_menu_content.set_visible(False)
        self._content_header.set_visible(True)
        self.content_stack.set_visible_child(self._weather_page)
        self._update_sidebar_buttons_state()
        self._update_header_title()
        self.warning_banner.set_revealed(self._has_warning)
        # Rafraîchir la météo de la ville courante
        self.data = None
        self.refresh()

    def _show_weather(self) -> None:
        self.sidebar_page.set_visible(True)
        self.split_view.set_show_content(False)
        self.split_view.set_collapsed(False)
        self.sidebar_collapsed = False
        self.city_scrolled.set_visible(True)
        self.route_box.set_visible(False)
        self.sidebar_switch_box.set_visible(True)
        self._stop_mouse_poll()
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
        self.sidebar_collapsed = False
        self.city_scrolled.set_visible(False)
        self.route_box.set_visible(True)
        self.sidebar_switch_box.set_visible(True)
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
        self._start_mouse_poll()

    def _start_mouse_poll(self) -> None:
        """Démarre le polling de position souris sur la carte OSM (250 ms)."""
        self._stop_mouse_poll()
        if self.route_map is not None:
            self._mouse_poll_timer = GLib.timeout_add(250, self._poll_mouse_pos)

    def _stop_mouse_poll(self) -> None:
        """Arrête le polling de position souris."""
        if self._mouse_poll_timer is not None:
            GLib.source_remove(self._mouse_poll_timer)
            self._mouse_poll_timer = None

    def _poll_mouse_pos(self) -> bool:
        """Lit la position souris via JS et met à jour la bulle hover si besoin."""
        if self.route_map is None or self._route_hover_popover is None:
            return False

        def on_pos(lat, lon):
            if lat is None or lon is None:
                return
            if self._last_hover_pos == (lat, lon):
                return
            self._last_hover_pos = (lat, lon)
            # Récupère les coordonnées écran via le contrôleur de mouvement
            # (le dernier x/y connu n'est pas dispo ici, on utilise 0,0 pour le pointing)
            self._fetch_hover_weather(lat, lon, 0, 0)

        self._get_mouse_pos(on_pos)
        return True  # continuer le timer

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
                route = self._osrm_route(lon1, lat1, lon2, lat2,
                                         getattr(self, "_route_waypoints", []))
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

    def _osrm_route(self, lon1: float, lat1: float, lon2: float, lat2: float,
                    waypoints: list[tuple[float, float]] | None = None) -> dict | None:
        """Appelle l'API OSMR pour calculer un itinéraire voiture, avec waypoints optionnels."""
        coords = [f"{lon1},{lat1}"]
        if waypoints:
            for lat, lon in waypoints:
                coords.append(f"{lon},{lat}")
        coords.append(f"{lon2},{lat2}")
        url = (
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{';'.join(coords)}"
            f"?overview=full&geometries=geojson&steps=true"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "gnomy-weather-linux/1.0"})
        with urllib.request.urlopen(req, timeout=15) as response:
            data = json.loads(response.read().decode())
        routes = data.get("routes") or []
        if not routes:
            return None
        return routes[0]

    def _on_map_click(self, gesture, n_press, x, y) -> None:
        """Clic sur la carte OSM : ajoute un point de passage et recalcule."""
        if self.route_map is None:
            return

        def on_js_result(webview, async_result, user_data):
            try:
                js_value = webview.evaluate_javascript_finish(async_result)
                pos_str = js_value.to_string() if js_value else "{}"
                pos = json.loads(pos_str) if pos_str else {}
                lat = pos.get("lat")
                lon = pos.get("lon")
                if lat is None or lon is None:
                    return
                if not hasattr(self, "_route_waypoints"):
                    self._route_waypoints = []
                self._route_waypoints.append((float(lat), float(lon)))
                # Affiche le marqueur dans la carte JS
                self._run_route_js(f"window.gnomyRoute.addWaypoint({float(lat)}, {float(lon)});")
                # Recalcule l'itinéraire avec le nouveau waypoint
                start = self.route_start_entry.get_text().strip()
                end = self.route_end_entry.get_text().strip()
                if start and end:
                    GLib.idle_add(self._recalc_with_waypoints, start, end)
            except Exception:  # noqa: BLE001
                pass

        try:
            self.route_map.evaluate_javascript(
                "window.gnomyRoute.getLastClickPos();",
                -1, None, None, None, on_js_result, None,
            )
        except Exception:  # noqa: BLE001
            pass

    def _recalc_with_waypoints(self, start: str, end: str) -> None:
        """Recalcule l'itinéraire avec les waypoints actuels."""
        c1 = self._geocode_place(start)
        c2 = self._geocode_place(end)
        if c1 is None or c2 is None:
            return
        (lat1, lon1), (lat2, lon2) = c1, c2
        route = self._osrm_route(lon1, lat1, lon2, lat2,
                                 getattr(self, "_route_waypoints", []))
        if route:
            self._display_route(route, lat1, lon1, lat2, lon2)

    def _on_route_map_load_changed(self, webview, event) -> None:
        """La carte Leaflet est chargée : on peut lui envoyer du JavaScript."""
        finished = None
        if _webkit_ns is not None:
            finished = getattr(getattr(_webkit_ns, "LoadEvent", None), "FINISHED", None)
        if finished is not None and event == finished:
            self._route_map_ready = True
        elif event == 3:  # FINISHED fallback
            self._route_map_ready = True

    def _on_map_motion(self, _controller, x: float, y: float) -> None:
        """Bulle météo compacte qui suit la souris sur la carte OSM."""
        now = time.monotonic()
        if now - self._last_hover_update < 1.5:
            return
        self._last_hover_update = now

        if self.route_map is None or self._route_hover_popover is None:
            return

        # Récupère la position géographique de la souris via JavaScript
        def on_pos(lat, lon):
            if lat is None or lon is None:
                return
            if self._last_hover_pos == (lat, lon):
                return
            self._last_hover_pos = (lat, lon)
            self._fetch_hover_weather(lat, lon, x, y)

        self._get_mouse_pos(on_pos)

        # Positionne immédiatement la bulle au curseur (apparaît avant les données)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        self._route_hover_popover.set_pointing_to(rect)
        if not self._route_hover_popover.get_visible():
            self._route_hover_popover.popup()
        return False

    def _get_mouse_pos(self, callback) -> None:
        """Récupère lat/lon de la souris via JavaScript (asynchrone)."""
        if self.route_map is None:
            callback(None, None)
            return

        def on_js_result(webview, async_result, user_data):
            try:
                js_value = webview.evaluate_javascript_finish(async_result)
                pos_str = js_value.to_string() if js_value else "{}"
                pos = json.loads(pos_str) if pos_str else {}
                callback(pos.get("lat"), pos.get("lon"))
            except Exception:  # noqa: BLE001
                callback(None, None)

        try:
            self.route_map.evaluate_javascript(
                "window.gnomyRoute.getMousePos();",
                -1, None, None, None, on_js_result, None,
            )
        except Exception:  # noqa: BLE001
            callback(None, None)

    def _fetch_hover_weather(self, lat: float, lon: float, x: float, y: float) -> None:
        """Récupère météo + altitude + pluie récente pour la position souris."""

        def worker():
            forecast = None
            try:
                params = {
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,weather_code,precipitation",
                    "timezone": "auto",
                }
                url = (
                    "https://api.open-meteo.com/v1/forecast?"
                    + urllib.parse.urlencode(params)
                )
                with urllib.request.urlopen(url, timeout=10) as resp:
                    forecast = json.loads(resp.read().decode("utf-8"))
            except Exception:  # noqa: BLE001
                pass

            elevation = None
            try:
                url = (
                    "https://elevation-api.open-meteo.com/v1/elevation?"
                    f"latitude={lat}&longitude={lon}"
                )
                with urllib.request.urlopen(url, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    elevation = data.get("elevation", [None])[0]
            except Exception:  # noqa: BLE001
                pass

            rain_info = None
            try:
                end = datetime.now()
                start = end - timedelta(hours=6)
                params = {
                    "latitude": lat,
                    "longitude": lon,
                    "start_date": start.strftime("%Y-%m-%d"),
                    "end_date": end.strftime("%Y-%m-%d"),
                    "hourly": "precipitation",
                    "timezone": "auto",
                }
                url = (
                    "https://archive-api.open-meteo.com/v1/archive?"
                    + urllib.parse.urlencode(params)
                )
                with urllib.request.urlopen(url, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    hourly = data.get("hourly", {})
                    times = hourly.get("time", [])
                    precip = hourly.get("precipitation", [])
                    # Dernière précipitation non nulle
                    for i in range(len(times) - 1, -1, -1):
                        if precip[i] and precip[i] > 0:
                            rain_info = (times[i], precip[i])
                            break
            except Exception:  # noqa: BLE001
                pass

            GLib.idle_add(
                self._update_hover_bubble,
                lat, lon, forecast, elevation, rain_info, x, y,
            )

        threading.Thread(target=worker, daemon=True).start()

    def _update_hover_bubble(
        self, lat, lon, forecast, elevation, rain_info, x, y
    ) -> None:
        """Met à jour le contenu de la bulle hover avec les infos météo (compacte)."""
        if self._route_hover_popover is None:
            return

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(8)
        box.set_margin_end(8)

        # Ligne 1 : icône + température
        line1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        line1.set_valign(Gtk.Align.CENTER)

        icon = Gtk.Image()
        icon.set_pixel_size(16)
        line1.append(icon)

        temp_label = Gtk.Label(label="— °C", xalign=0)
        temp_label.add_css_class("subtitle-1")
        line1.append(temp_label)

        box.append(line1)

        # Ligne 2 : pluie (si applicable)
        rain_label = Gtk.Label(label="", xalign=0)
        rain_label.set_css_classes(["dim-label"])
        box.append(rain_label)

        # Ligne 3 : altitude
        alt_label = Gtk.Label(label="", xalign=0)
        alt_label.set_css_classes(["dim-label"])
        box.append(alt_label)

        # Remplir les données
        if forecast:
            current = forecast.get("current", {})
            temp = current.get("temperature_2m")
            code = current.get("weather_code", 3)
            precip = current.get("precipitation", 0)

            if temp is not None:
                temp_label.set_text(
                    f"{weather.format_temp(temp, self.unit)}"
                )

            is_day = bool(current.get("is_day", 1))
            path = weather_icon_path(code, is_day)
            if path:
                icon.set_from_file(path)

            if precip and precip > 0:
                rain_label.set_text(
                    f"Pluie : {precip:.1f} mm/h (maintenant)"
                )
            elif rain_info:
                time_str, amount = rain_info
                rain_label.set_text(
                    f"Pluie : {amount:.1f} mm à {time_str[11:16]}"
                )

        if elevation is not None:
            alt_label.set_text(f"Altitude : {elevation:.0f} m")

        self._route_hover_popover.set_child(box)
        if not self._route_hover_popover.get_visible():
            self._route_hover_popover.popup()

    def _run_route_js(self, script: str) -> None:
        """Exécute un fragment JavaScript sur la carte (feu et oublie)."""
        if self.route_map is None:
            return
        try:
            # WebKitGTK 6.0 (GTK4) : -1 = longueur automatique (octets)
            if hasattr(self.route_map, "evaluate_javascript"):
                self.route_map.evaluate_javascript(script, -1, None, None, None, None, None)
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
        """Affiche le champ de recherche dans la sidebar (pas l'accueil)."""
        if self.sidebar_search_box is None:
            return
        visible = self.sidebar_search_box.get_visible()
        if visible:
            self.sidebar_search_box.set_visible(False)
            if self.sidebar_search_entry is not None:
                self.sidebar_search_entry.set_text("")
            self._clear_sidebar_search_results()
            return
        self.sidebar_search_box.set_visible(True)
        if self.sidebar_search_entry is not None:
            self.sidebar_search_entry.set_text("")
            self.sidebar_search_entry.grab_focus()
        self._clear_sidebar_search_results()

    # ---- Recherche d'accueil : suggestions en cartes animées ------------
    def _on_sidebar_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if self._search_source is not None:
            GLib.source_remove(self._search_source)
            self._search_source = None
        query = entry.get_text().strip()
        if len(query) < 2:
            self._clear_sidebar_search_results()
            return

        def fire() -> bool:
            self._search_source = None
            self._run_async(
                lambda: weather.search_city(query, 10),
                self._on_sidebar_suggestions,
                "Recherche indisponible.",
            )
            return False

        self._search_source = GLib.timeout_add(350, fire)

    def _clear_sidebar_search_results(self) -> None:
        if self.sidebar_search_results is None:
            return
        child = self.sidebar_search_results.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.sidebar_search_results.remove(child)
            child = nxt
        self.sidebar_search_results.set_visible(False)

    def _on_sidebar_suggestions(self, results) -> None:
        self._clear_sidebar_search_results()
        if not results or self.sidebar_search_results is None:
            return
        self.sidebar_search_results.set_visible(True)
        for place in results[:10]:
            btn = Gtk.Button(label=f"{place.get('name', '')} — {place.get('country', '')}", xalign=0)
            btn.add_css_class("flat")
            btn.connect("clicked", lambda _b, p=place: self._on_sidebar_search_select(p))
            self.sidebar_search_results.append(btn)

    def _on_sidebar_search_select(self, place: dict) -> None:
        self._add_place(place)
        if self.sidebar_search_box is not None:
            self.sidebar_search_box.set_visible(False)
        if self.sidebar_search_entry is not None:
            self.sidebar_search_entry.set_text("")
        self._clear_sidebar_search_results()

    def _on_sidebar_search_key(self, _ctrl, keyval, _keycode, _state) -> bool:
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gdk
        if keyval == Gdk.KEY_Escape:
            if self.sidebar_search_box is not None:
                self.sidebar_search_box.set_visible(False)
            if self.sidebar_search_entry is not None:
                self.sidebar_search_entry.set_text("")
            self._clear_sidebar_search_results()
            return True
        return False

    def _on_sidebar_search_activate(self, entry: Gtk.SearchEntry) -> None:
        # Si un seul résultat, l'ajouter directement
        pass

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
                lambda: weather.search_city(query, 10),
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
        name_key = normalized["name"].strip().lower()
        for i, existing in enumerate(self.places):
            # Même ville par coordonnées (tolérance ~1 km)
            if (abs(existing["latitude"] - normalized["latitude"]) < 0.01
                    and abs(existing["longitude"] - normalized["longitude"]) < 0.01):
                self.current_index = i
                break
            # Même nom de ville (insensible à la casse)
            if existing.get("name", "").strip().lower() == name_key:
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
        # Mode comparaison : les deux villes fusionnent en une carte scindée
        if self.comparison_active and len(self.comparison_places) == 2:
            self._render_comparison_merged_card()
            return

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

            # ---- Drag & Drop : ville source -> ville cible (comparaison) ----
            drag_source = Gtk.DragSource()
            drag_source.set_actions(Gdk.DragAction.MOVE)
            drag_source.connect("drag-begin", self._on_drag_begin, i)
            row.add_controller(drag_source)

            drop_target = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)
            drop_target.connect("drop", self._on_drop, row, i)
            row.add_controller(drop_target)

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

    def _render_comparison_merged_card(self) -> None:
        """Carte fusionnée dans la sidebar : deux moitiés côte à côte (ville1 | ville2)."""
        row = Gtk.ListBoxRow(css_classes=["city-row"])
        overlay = Gtk.Overlay()
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)

        # Deux moitiés côte à côte
        halves = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        halves.set_hexpand(True)
        halves.set_vexpand(True)

        for pos, place in enumerate(self.comparison_places):
            half = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            half.set_hexpand(True)
            half.set_vexpand(True)
            half.add_css_class("comparison-merged-half")
            half.set_margin_top(8)
            half.set_margin_bottom(8)
            half.set_margin_start(8)
            half.set_margin_end(8)

            area = Gtk.DrawingArea()
            area.set_hexpand(True)
            area.set_vexpand(True)
            area.set_valign(Gtk.Align.FILL)
            area.set_size_request(-1, 56)

            name_lbl = Gtk.Label(label=place.get("name") or "Ma position", xalign=0.5, ellipsize=2)
            name_lbl.add_css_class("city-name")
            temp_lbl = Gtk.Label(label="—", xalign=0.5)
            temp_lbl.add_css_class("dim-label")

            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            content.set_hexpand(True)
            content.set_vexpand(True)
            content.append(name_lbl)
            content.append(temp_lbl)

            half_overlay = Gtk.Overlay()
            half_overlay.set_child(area)
            half_overlay.add_overlay(content)
            half.append(half_overlay)

            # Croix de fermeture visible au survol
            close_btn = Gtk.Button(icon_name="window-close-symbolic")
            close_btn.add_css_class("flat")
            close_btn.add_css_class("circular")
            close_btn.set_valign(Gtk.Align.START)
            close_btn.set_halign(Gtk.Align.END)
            close_btn.set_size_request(20, 20)
            close_btn.set_opacity(0.0)
            close_btn.connect("clicked", lambda _b: self._exit_comparison())
            half_overlay.add_overlay(close_btn)

            motion = Gtk.EventControllerMotion()
            def on_enter(_c, _x, _y, btn=close_btn):
                btn.set_opacity(1.0)
            def on_leave(_c, btn=close_btn):
                btn.set_opacity(0.0)
            motion.connect("enter", on_enter)
            motion.connect("leave", on_leave)
            half_overlay.add_controller(motion)

            bg = AnimatedBackground(
                area,
                on_luminance=lambda light, box=content: _set_on_light(box, light),
            )

            def apply_weather(data, _temp=temp_lbl, _bg=bg, _place=place):
                current = (data or {}).get("current") or {}
                code = current.get("weather_code", 3)
                is_day = bool(current.get("is_day", 1))
                _bg.set_condition(weather_bg_key(code, is_day))
                temp = weather.format_temp(current.get("temperature_2m"), self.unit)
                _temp.set_text(temp)

            self._run_async(
                lambda p=place: weather.fetch_forecast(
                    float(p["latitude"]), float(p["longitude"])),
                apply_weather,
                None,
            )

            halves.append(half)

        overlay.set_child(halves)

        # Arborescence partagée sous la carte fusionnée
        arrow = Gtk.Button()
        arrow.add_css_class("comparison-arrow")
        arrow.set_tooltip_text("Afficher / masquer l'arborescence")
        arrow.set_valign(Gtk.Align.CENTER)
        arrow.set_halign(Gtk.Align.START)
        arrow.set_size_request(24, 24)
        arrow_icon = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        arrow_icon.set_pixel_size(14)
        arrow.set_child(arrow_icon)
        arrow.connect("clicked", lambda _b: self._toggle_shared_tree())

        label = Gtk.Label(label="Vue pour les deux villes", xalign=0)
        label.add_css_class("city-name")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.set_margin_start(8)
        header.set_margin_end(8)
        header.set_margin_top(4)
        header.set_margin_bottom(4)
        header.append(arrow)
        header.append(label)

        tree = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        tree.add_css_class("comparison-tree")
        tree.set_visible(False)
        tree.set_margin_start(16)

        self._shared_tree_buttons = []
        for key, lbl in (("previsions", "Prévisions"), ("carte", "Carte météo"),
                         ("historique", "Historique"), ("climat", "Climat modélisé")):
            btn = Gtk.Button(label=lbl, xalign=0)
            btn.add_css_class("flat")
            btn.add_css_class("comparison-tree-item")
            btn.set_hexpand(True)
            btn.set_margin_top(2)
            btn.set_margin_bottom(2)
            if self.comparison_tab == key:
                btn.add_css_class("active")
            btn.connect("clicked", lambda _b, k=key: self._select_tab(k))
            tree.append(btn)
            self._shared_tree_buttons.append(btn)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        inner.append(overlay)
        inner.append(header)
        inner.append(tree)
        row.set_child(inner)

        self._shared_tree_arrow = arrow   # type: ignore[attr-defined]
        self._shared_tree = tree          # type: ignore[attr-defined]

        self.city_list.append(row)

    # ---- Drag & Drop : ville sur ville -> comparaison ----------------------

    def _on_drag_begin(self, source, _drag, index: int) -> None:
        self._drag_source_index = index
        source.set_content(Gdk.ContentProvider.new_for_value(
            Gdk.ContentFormats.builder()
            .add_mime_type("text/plain;charset=utf-8")
            .build(),
            str(index),
        ))

    def _on_drop(self, target, value, _x, _y, row, target_index: int) -> bool:
        try:
            source_index = int(value)
        except (TypeError, ValueError):
            return False
        self._drag_source_index = None
        if source_index is None or source_index == target_index:
            return False
        if not (0 <= source_index < len(self.places) and
                0 <= target_index < len(self.places)):
            return False
        self._enter_comparison(source_index, target_index)
        return True

    def _enter_comparison(self, idx_a: int, idx_b: int) -> None:
        """Passe en vue comparaison : deux villes côte à côte."""
        self.comparison_places = [self.places[idx_a], self.places[idx_b]]
        self.comparison_tab = "previsions"  # onglet partagé par les deux villes
        self.comparison_active = True
        self._build_comparison_page()
        self.content_stack.set_visible_child_name("comparison_page")
        self._apply_css_classes()

    def _exit_comparison(self) -> None:
        """Quitte la comparaison, revient à l'affichage simple."""
        self.comparison_active = False
        self.comparison_places = []
        self.content_stack.set_visible_child_name("weather_page")
        self._apply_css_classes()

    # ---- Vue comparaison : construction ------------------------------------

    def _build_comparison_page(self) -> None:
        """Construit la page de comparaison : deux blocs côte à côte (sans sidebar dédiée)."""
        if self._comparison_page is not None:
            try:
                self.content_stack.remove(self._comparison_page)
            except Exception:  # noqa: BLE001
                pass

        page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        page.set_hexpand(True)
        page.set_vexpand(True)
        page.set_margin_top(8)
        page.set_margin_start(8)
        page.set_margin_end(8)
        page.set_margin_bottom(8)
        page.add_css_class("comparison-main")

        self._comparison_blocs = []
        for pos in range(2):
            bloc = self._build_city_bloc(pos)
            page.append(bloc)
            self._comparison_blocs.append(bloc)

        self._comparison_page = page
        self.content_stack.add_named(page, "comparison_page")

        # Charger les données des deux villes
        for pos in range(2):
            self._fetch_comparison_data(pos)

    def _build_city_panel(self, pos: int, place: dict) -> Gtk.Widget:
        """Carte de ville dans la sidebar avec arbre déroulant (flèche à gauche)."""
        name = place.get("name") or "Ma position"
        country = place.get("country") or ""

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.add_css_class("comparison-city-card")
        box.set_margin_top(4)
        box.set_margin_bottom(4)

        # En-tête de la carte : flèche + nom + pays
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("comparison-city-header")
        header.set_halign(Gtk.Align.FILL)
        header.set_valign(Gtk.Align.CENTER)
        header.set_margin_top(4)
        header.set_margin_bottom(4)
        header.set_margin_start(4)
        header.set_margin_end(4)

        arrow = Gtk.Button()
        arrow.add_css_class("comparison-arrow")
        arrow.set_tooltip_text("Afficher / masquer l'arborescence")
        arrow.set_valign(Gtk.Align.CENTER)
        arrow.set_halign(Gtk.Align.START)
        arrow.set_size_request(24, 24)
        arrow_icon = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        arrow_icon.set_pixel_size(14)
        arrow.set_child(arrow_icon)
        arrow.connect("clicked", lambda _b, p=pos: self._toggle_tree(p))

        name_label = Gtk.Label(label=name, xalign=0, ellipsize=2)
        name_label.add_css_class("city-name")
        name_label.set_hexpand(True)

        sub_label = Gtk.Label(label=country, xalign=0, ellipsize=2)
        sub_label.add_css_class("dim-label")
        sub_label.set_hexpand(True)

        header.append(arrow)
        header.append(name_label)
        header.append(sub_label)
        box.append(header)

        box._pos = pos   # type: ignore[attr-defined]

        return box

    # ---- Arborescence partagée (pilote les deux villes en même temps) ----

    def _build_shared_tree(self, parent: Gtk.Widget) -> None:
        """Construit l'arborescence unique de la comparaison, placée dans la sidebar."""
        self._shared_tree_visible = False

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.set_margin_top(4)
        header.set_margin_start(8)
        header.set_margin_end(8)
        header.set_margin_bottom(4)

        arrow = Gtk.Button()
        arrow.add_css_class("comparison-arrow")
        arrow.set_tooltip_text("Afficher / masquer l'arborescence")
        arrow.set_valign(Gtk.Align.CENTER)
        arrow.set_halign(Gtk.Align.START)
        arrow.set_size_request(24, 24)
        arrow_icon = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        arrow_icon.set_pixel_size(14)
        arrow.set_child(arrow_icon)
        arrow.connect("clicked", lambda _b: self._toggle_shared_tree())

        label = Gtk.Label(label="Vue pour les deux villes", xalign=0)
        label.add_css_class("city-name")

        header.append(arrow)
        header.append(label)
        parent.append(header)

        tree = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        tree.add_css_class("comparison-tree")
        tree.set_visible(False)
        tree.set_margin_start(16)

        tab_labels = {
            "previsions": "Prévisions",
            "carte": "Carte météo",
            "historique": "Historique",
            "climat": "Climat modélisé",
        }
        self._shared_tree_buttons = []
        for key, label in (("previsions", "Prévisions"), ("carte", "Carte météo"),
                           ("historique", "Historique"), ("climat", "Climat modélisé")):
            btn = Gtk.Button(label=label, xalign=0)
            btn.add_css_class("flat")
            btn.add_css_class("comparison-tree-item")
            btn.set_hexpand(True)
            btn.set_margin_top(2)
            btn.set_margin_bottom(2)
            if self.comparison_tab == key:
                btn.add_css_class("active")
            btn.connect("clicked", lambda _b, k=key: self._select_tab(k))
            tree.append(btn)
            self._shared_tree_buttons.append(btn)

        parent.append(tree)

        self._shared_tree_arrow = arrow   # type: ignore[attr-defined]
        self._shared_tree = tree          # type: ignore[attr-defined]

    def _toggle_shared_tree(self) -> None:
        """Affiche / masque l'arborescence partagée."""
        tree = self._shared_tree   # type: ignore[attr-defined]
        arrow = self._shared_tree_arrow   # type: ignore[attr-defined]
        visible = tree.get_visible()
        tree.set_visible(not visible)
        self._shared_tree_visible = not visible
        arrow_child = arrow.get_child()
        if isinstance(arrow_child, Gtk.Image):
            arrow_child.set_from_icon_name(
                "pan-down-symbolic" if not visible else "pan-up-symbolic")

    def _select_tab(self, key: str) -> None:
        """Sélectionne un onglet partagé pour les deux villes de la comparaison."""
        self.comparison_tab = key
        tab_labels = {
            "previsions": "Prévisions",
            "carte": "Carte météo",
            "historique": "Historique",
            "climat": "Climat modélisé",
        }
        for btn in self._shared_tree_buttons:   # type: ignore[attr-defined]
            active = btn.get_label() == tab_labels.get(key, "")
            if active:
                btn.add_css_class("active")
            else:
                btn.remove_css_class("active")
        for pos in range(len(self._comparison_blocs)):
            self._render_city_bloc(pos)

    def _build_city_bloc(self, pos: int) -> Gtk.Widget:
        """Bloc météo d'une ville dans la zone principale (côte à côte)."""
        place = self.comparison_places[pos]
        name = place.get("name") or "Ma position"

        # Overlay avec fond animé propre à chaque bloc
        overlay = Gtk.Overlay()
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)

        area = Gtk.DrawingArea()
        area.set_hexpand(True)
        area.set_vexpand(True)
        area.set_valign(Gtk.Align.FILL)
        overlay.set_child(area)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.add_css_class("comparison-city-bloc")
        box.set_hexpand(True)
        box.set_vexpand(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("comparison-bloc-header")
        header.set_margin_top(4)
        header.set_margin_start(4)
        header.set_margin_end(4)
        header.set_margin_bottom(2)

        icon = Gtk.Image()
        icon.set_pixel_size(24)
        header.append(icon)

        name_label = Gtk.Label(label=name, xalign=0, ellipsize=2)
        name_label.add_css_class("city-name")
        name_label.set_hexpand(True)
        header.append(name_label)

        sub_label = Gtk.Label(label="Chargement…", xalign=0, ellipsize=2)
        sub_label.add_css_class("dim-label")
        sub_label.set_hexpand(True)
        header.append(sub_label)

        # Petite croix de fermeture (visible au survol)
        close_btn = Gtk.Button(icon_name="window-close-symbolic")
        close_btn.add_css_class("flat")
        close_btn.add_css_class("circular")
        close_btn.set_valign(Gtk.Align.CENTER)
        close_btn.set_size_request(24, 24)
        close_btn.set_opacity(0.0)
        close_btn.connect("clicked", lambda _b: self._exit_comparison())
        header.append(close_btn)

        box.append(header)

        # Hero : même structure que la vue météo d'une ville
        # (icône, température, condition, sous-ligne, mise à jour).
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hero.set_hexpand(True)
        hero.set_vexpand(True)
        hero_icon = Gtk.Image()
        hero_icon.set_pixel_size(48)
        hero_temp = Gtk.Label(label="—", xalign=0.5, justify=Gtk.Justification.CENTER)
        hero_condition = Gtk.Label(label="—", xalign=0.5, justify=Gtk.Justification.CENTER)
        hero_sub = Gtk.Label(label="—", xalign=0.5, justify=Gtk.Justification.CENTER, wrap=True)
        hero_updated = Gtk.Label(label="", xalign=0.5, justify=Gtk.Justification.CENTER)
        hero.append(hero_icon)
        hero.append(hero_temp)
        hero.append(hero_condition)
        hero.append(hero_sub)
        hero.append(hero_updated)
        box.append(hero)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        content.add_css_class("comparison-bloc-content")
        content.set_hexpand(True)
        content.set_vexpand(True)
        content.set_margin_start(4)
        content.set_margin_end(4)
        content.set_margin_bottom(4)
        box.append(content)

        overlay._icon = icon      # type: ignore[attr-defined]
        overlay._sub = sub_label  # type: ignore[attr-defined]
        overlay._content = content  # type: ignore[attr-defined]
        overlay._pos = pos        # type: ignore[attr-defined]
        overlay._hero_icon = hero_icon      # type: ignore[attr-defined]
        overlay._hero_temp = hero_temp      # type: ignore[attr-defined]
        overlay._hero_condition = hero_condition  # type: ignore[attr-defined]
        overlay._hero_sub = hero_sub      # type: ignore[attr-defined]
        overlay._hero_updated = hero_updated  # type: ignore[attr-defined]
        overlay._close_btn = close_btn  # type: ignore[attr-defined]

        overlay.add_overlay(box)

        # Fond animé pour ce bloc
        bg = AnimatedBackground(
            area,
            on_luminance=lambda light, box=box: _set_on_light(box, light),
        )
        box._bg = bg  # type: ignore[attr-defined]

        # Révéler la croix au survol
        motion = Gtk.EventControllerMotion()
        def on_enter(_c, _x, _y):
            close_btn.set_opacity(1.0)
        def on_leave(_c):
            close_btn.set_opacity(0.0)
        motion.connect("enter", on_enter)
        motion.connect("leave", on_leave)
        overlay.add_controller(motion)

        return overlay

    def _fetch_comparison_data(self, pos: int) -> None:
        """Récupère prévisions + historique pour une ville de la comparaison."""
        place = self.comparison_places[pos]
        lat = float(place["latitude"])
        lon = float(place["longitude"])

        def worker():
            forecast = weather.fetch_forecast(lat, lon)
            history = self._fetch_history_raw(lat, lon)
            GLib.idle_add(self._on_comparison_data_loaded, pos, forecast, history)

        threading.Thread(target=worker, daemon=True).start()

    def _fetch_history_raw(self, lat: float, lon: float) -> dict | None:
        """Appelle l'API archive Open-Meteo pour l'historique (15 derniers jours)."""
        import urllib.request
        import urllib.parse
        import json
        try:
            end = datetime.now()
            start = datetime.fromordinal(end.toordinal() - 15)
            params = {
                "latitude": lat,
                "longitude": lon,
                "start_date": start.strftime("%Y-%m-%d"),
                "end_date": end.strftime("%Y-%m-%d"),
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,windspeed_10m_max,winddirection_10m_dominant",
                "timezone": "auto",
            }
            url = "https://archive-api.open-meteo.com/v1/archive?" + urllib.parse.urlencode(params)
            with urllib.request.urlopen(url, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None

    def _on_comparison_data_loaded(self, pos: int, forecast, history) -> None:
        """Callback quand les données d'une ville de comparaison sont chargées."""
        self._comparison_data[pos] = {"forecast": forecast, "history": history}
        self._render_city_bloc(pos)

    def _render_city_bloc(self, pos: int) -> None:
        """Rend le bloc d'une ville selon l'onglet sélectionné."""
        bloc = self._comparison_blocs[pos]
        content = bloc._content   # type: ignore[attr-defined]
        self._clear(content)

        data = self._comparison_data.get(pos, {})
        forecast = data.get("forecast")
        history = data.get("history")
        place = self.comparison_places[pos]
        tab = self.comparison_tab  # onglet partagé

        # Sous-titre (température actuelle si dispo)
        sub = bloc._sub   # type: ignore[attr-defined]
        icon = bloc._icon   # type: ignore[attr-defined]
        if forecast:
            current = forecast.get("current") or {}
            code = current.get("weather_code", 3)
            is_day = bool(current.get("is_day", 1))
            temp = weather.format_temp(current.get("temperature_2m"), self.unit)
            sub.set_text(f"{temp} • {weather.weather_label(code)}")
            try:
                path = weather_icon_path(code, is_day)
                if path:
                    icon.set_from_file(path)
            except Exception:  # noqa: BLE001
                pass
            # Hero (même remplissage que la vue météo d'une ville)
            hero_icon = bloc._hero_icon   # type: ignore[attr-defined]
            hero_temp = bloc._hero_temp   # type: ignore[attr-defined]
            hero_condition = bloc._hero_condition   # type: ignore[attr-defined]
            hero_sub = bloc._hero_sub   # type: ignore[attr-defined]
            hero_updated = bloc._hero_updated   # type: ignore[attr-defined]
            _set_weather_image(hero_icon, code, is_day)
            hero_condition.set_text(
                weather.weather_label(code) + ("" if is_day else " (nuit)"))
            feels = weather.format_temp(current.get("apparent_temperature"), self.unit)
            hero_temp.set_text(temp)
            daily = forecast.get("daily") or {}
            tmax = (daily.get("temperature_2m_max") or [None])[0]
            tmin = (daily.get("temperature_2m_min") or [None])[0]
            hero_sub.set_text(
                f"Ressenti {feels} · "
                f"{weather.format_temp(tmax, self.unit)} / {weather.format_temp(tmin, self.unit)}")
            hero_updated.set_text(f"Mis à jour à {datetime.now():%H:%M}")
        else:
            sub.set_text("Chargement…")

        if tab == "previsions":
            self._render_bloc_previsions(content, forecast)
        elif tab == "carte":
            self._render_bloc_map(content, pos)
        elif tab == "historique":
            self._render_bloc_history(content, history)
        elif tab == "climat":
            self._render_bloc_climat(content, history)

    def _render_bloc_previsions(self, container, forecast: dict | None) -> None:
        """Affiche les prévisions quotidiennes (15 jours) dans un bloc de comparaison."""
        if not forecast:
            container.append(self._label("Prévisions indisponibles.", "dim-label"))
            return
        daily = forecast.get("daily") or {}
        times = daily.get("time") or []
        codes = daily.get("weather_code") or []
        tmax = daily.get("temperature_2m_max") or []
        tmin = daily.get("temperature_2m_min") or []
        for i in range(min(15, len(times))):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("comparison-day-row")
            row.set_margin_top(2)
            row.set_margin_bottom(2)
            row.set_valign(Gtk.Align.CENTER)
            day_date = datetime.strptime(times[i], "%Y-%m-%d")
            name = "Aujourd'hui" if i == 0 else WEEKDAYS[(day_date.weekday() + 1) % 7]
            row.append(self._label(name, "comparison-day-name"))
            row.append(self._weather_image_widget(codes[i] if i < len(codes) else 3, True, 20))
            hi = weather.format_temp(tmax[i] if i < len(tmax) else None, self.unit)
            lo = weather.format_temp(tmin[i] if i < len(tmin) else None, self.unit)
            row.append(self._label(f"{hi} / {lo}", "comparison-day-temp"))

            # Clic sur la ligne : popup détail quotidien (graphique horaire)
            click = Gtk.GestureClick()
            click.connect("pressed", lambda _g, _n, _x, _y, i=i, f=forecast: self._show_day_detail_popover(row, i, f))
            row.add_controller(click)

            container.append(row)

    def _weather_image_widget(self, code: int, is_day: bool, size: int = 24) -> Gtk.Image:
        """Crée une Gtk.Image pour un code météo."""
        path = weather_icon_path(code, is_day)
        if path:
            image = Gtk.Image.new_from_file(path)
        else:
            image = Gtk.Image.new_from_icon_name(weather.weather_icon_name(code, is_day))
        image.set_pixel_size(size)
        image.set_halign(Gtk.Align.CENTER)
        return image

    def _eval_webview_js(self, webview, script: str) -> None:
        """Envoie un script JS sur un WebView donné (WebKitGTK/WebKit2)."""
        try:
            if hasattr(webview, "evaluate_javascript"):
                webview.evaluate_javascript(script, -1, None, None, None, None, None)
            elif hasattr(webview, "run_javascript"):
                webview.run_javascript(script, None, None, None)
        except Exception:
            pass

    def _render_bloc_map(self, container, pos: int) -> None:
        """Affiche la carte OSM (Leaflet) pour une ville de la comparaison."""
        if _webkit_ns is None:
            container.append(self._label("Carte indisponible (WebKitGTK manquant).", "dim-label"))
            return
        place = self.comparison_places[pos]
        lat = float(place["latitude"])
        lon = float(place["longitude"])

        webview = _webkit_ns.WebView()
        webview.set_hexpand(True)
        webview.set_vexpand(True)
        container.append(webview)

        def on_load(_wv, event) -> None:
            finished = None
            if _webkit_ns is not None:
                LoadEvent = getattr(getattr(_webkit_ns, "LoadEvent", None), "FINISHED", None)
                if LoadEvent is not None:
                    finished = LoadEvent
            if finished is not None and event != finished:
                return
            data = (self._comparison_data.get(pos) or {}).get("forecast") or {}
            current = data.get("current") or {}
            code = current.get("weather_code", 3)
            temp = current.get("temperature_2m")
            temp_js = "null" if temp is None else repr(float(temp))
            try:
                self._eval_webview_js(webview, f"window.gnomyRoute.centerOn({lat}, {lon}, 10);")
                self._eval_webview_js(webview, f"window.gnomyRoute.addWeatherMarker({lat}, {lon}, {temp_js}, {code});")
            except Exception:
                pass

        try:
            webview.connect("load-changed", on_load)
            webview.load_uri("file://" + str(find_resource("route_map.html")))
        except Exception as exc:
            container.append(self._label(f"Erreur de chargement carte : {exc}", "dim-label"))

    def _render_bloc_history(self, container, history: dict | None) -> None:
        """Affiche l'historique météo (15 derniers jours, archive Open-Meteo)."""
        if not history:
            container.append(self._label("Historique indisponible.", "dim-label"))
            return
        daily = history.get("daily") or {}
        times = daily.get("time") or []
        codes = daily.get("weather_code") or []
        tmax = daily.get("temperature_2m_max") or []
        tmin = daily.get("temperature_2m_min") or []
        for i in range(min(15, len(times))):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("comparison-day-row")
            row.set_margin_top(2)
            row.set_margin_bottom(2)
            row.set_valign(Gtk.Align.CENTER)
            day_date = datetime.strptime(times[i], "%Y-%m-%d")
            name = "Aujourd'hui" if i == 0 else WEEKDAYS[(day_date.weekday() + 1) % 7]
            row.append(self._label(name, "comparison-day-name"))
            row.append(self._weather_image_widget(codes[i] if i < len(codes) else 3, True, 20))
            hi = weather.format_temp(tmax[i] if i < len(tmax) else None, self.unit)
            lo = weather.format_temp(tmin[i] if i < len(tmin) else None, self.unit)
            row.append(self._label(f"{hi} / {lo}", "comparison-day-temp"))
            container.append(row)

    # ---- Popup détail quotidien (graphique horaire) -----------------------

    def _show_day_detail_popover(self, row: Gtk.Widget, day_index: int,
                                 forecast: dict | None) -> None:
        """Ouvre une bulle avec le graphique horaire des températures pour un jour."""
        if not forecast:
            return
        daily = forecast.get("daily") or {}
        times = daily.get("time") or []
        if day_index >= len(times):
            return
        day_date_str = times[day_index]

        # Filtrer les données horaires pour ce jour
        hourly = forecast.get("hourly") or {}
        hourly_times = hourly.get("time") or []
        hourly_temps = hourly.get("temperature_2m") or []
        day_temps: list[tuple[int, float | None]] = []
        for ht, tp in zip(hourly_times, hourly_temps):
            if ht.startswith(day_date_str):
                try:
                    hour = int(ht.split("T")[1].split(":")[0])
                except Exception:
                    hour = 0
                day_temps.append((hour, tp))

        if not day_temps:
            return

        # Créer / réutiliser le popover
        if self._day_detail_popover is None:
            self._day_detail_popover = Gtk.Popover()
            self._day_detail_popover.add_css_class("day-detail-popover")
            self._day_detail_popover.set_position(Gtk.PositionType.BOTTOM)
            self._day_detail_popover.set_parent(row)
            self._day_detail_area = Gtk.DrawingArea()
            self._day_detail_area.set_hexpand(True)
            self._day_detail_area.set_vexpand(True)
            self._day_detail_area.set_size_request(340, 220)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.set_margin_top(6)
            box.set_margin_bottom(6)
            box.set_margin_start(8)
            box.set_margin_end(8)
            title = Gtk.Label(label=day_date_str, xalign=0)
            title.add_css_class("title")
            box.append(title)
            box.append(self._day_detail_area)
            self._day_detail_popover.set_child(box)
        else:
            try:
                self._day_detail_popover.unparent()
            except Exception:  # noqa: BLE001
                pass
            self._day_detail_popover.set_parent(row)
            # Mettre à jour le titre
            box = self._day_detail_popover.get_child()
            if box is not None:
                title = box.get_first_child()
                if isinstance(title, Gtk.Label):
                    title.set_text(day_date_str)

        # Redessiner le graphique
        self._day_detail_area.set_draw_func(self._draw_day_graph, day_temps)
        self._day_detail_area.queue_draw()

        if not self._day_detail_popover.get_visible():
            self._day_detail_popover.popup()

    def _draw_day_graph(self, area: Gtk.DrawingArea, cr, width: int,
                        height: int, day_temps: list[tuple[int, float | None]]) -> None:
        """Dessine le graphique horaire des températures pour un jour (Cairo)."""
        import math
        padding = 36
        top = 24
        bottom = height - 30
        left = padding
        right = width - padding

        # Données valides
        points = [(h, t) for h, t in day_temps if t is not None]
        if not points:
            return

        hours = [p[0] for p in points]
        temps = [p[1] for p in points]
        tmin = min(temps)
        tmax = max(temps)
        if tmax == tmin:
            tmax = tmin + 5

        # Axe Y (température)
        cr.set_source_rgba(0.5, 0.5, 0.5, 0.6)
        cr.set_line_width(1)
        cr.select_font_face("Sans", 0, 1)
        cr.set_font_size(10)
        for i in range(5):
            val = tmin + (tmax - tmin) * i / 4
            y = bottom - (val - tmin) / (tmax - tmin) * (bottom - top)
            cr.move_to(left - 8, y)
            cr.show_text(f"{val:.0f}°")

        # Axe X (heures) — toutes les 3h
        cr.set_source_rgba(0.5, 0.5, 0.5, 0.6)
        for h in range(0, 24, 3):
            x = left + h / 23 * (right - left)
            cr.move_to(x, bottom)
            cr.line_to(x, bottom + 4)
            cr.stroke()
            cr.move_to(x - 6, bottom + 14)
            cr.show_text(f"{h}h")

        # Ligne de température
        cr.set_source_rgba(0.2, 0.6, 1.0, 0.9)
        cr.set_line_width(2.5)
        cr.set_line_cap(1)  # ROUND
        first = True
        for h, t in points:
            x = left + h / 23 * (right - left)
            y = bottom - (t - tmin) / (tmax - tmin) * (bottom - top)
            if first:
                cr.move_to(x, y)
                first = False
            else:
                cr.line_to(x, y)
        cr.stroke()

        # Points
        cr.set_source_rgba(0.2, 0.6, 1.0, 1.0)
        for h, t in points:
            x = left + h / 23 * (right - left)
            y = bottom - (t - tmin) / (tmax - tmin) * (bottom - top)
            cr.arc(x, y, 3.5, 0, 2 * math.pi)
            cr.fill()

        # Encadré
        cr.set_source_rgba(0.3, 0.3, 0.3, 0.4)
        cr.set_line_width(1)
        cr.rectangle(left - 2, top - 2, right - left + 4, bottom - top + 4)
        cr.stroke()

    def _draw_daily_chart(self, area: Gtk.DrawingArea, cr, width: int,
                          height: int, data) -> None:
        """Courbe des températures max (rouge) et min (bleu) quotidiennes."""
        max_vals = self._daily_chart_values
        min_vals = self._daily_chart_mins
        if len(max_vals) < 2 or width <= 0 or height <= 0:
            return
        top_pad, bottom_pad = 10.0, 10.0
        all_vals = max_vals + min_vals
        vmin = min(all_vals) - 1.0
        vmax = max(all_vals) + 1.0
        span = (vmax - vmin) or 1.0
        step = width / len(max_vals)

        def to_points(vals):
            pts = []
            for i, v in enumerate(vals):
                x = step * i + step / 2
                y = top_pad + (1.0 - (v - vmin) / span) * (height - top_pad - bottom_pad)
                pts.append((x, y))
            return pts

        def trace_curve(pts):
            cr.move_to(*pts[0])
            for i in range(len(pts) - 1):
                p0 = pts[i - 1] if i > 0 else pts[i]
                p1 = pts[i]
                p2 = pts[i + 1]
                p3 = pts[i + 2] if i + 2 < len(pts) else p2
                c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
                c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
                cr.curve_to(c1[0], c1[1], c2[0], c2[1], p2[0], p2[1])

        max_pts = to_points(max_vals)
        min_pts = to_points(min_vals)
        bottom = height - bottom_pad + 4

        # Remplissage dégradé entre les deux courbes
        cr.new_path()
        trace_curve(max_pts)
        for pt in reversed(min_pts):
            cr.line_to(pt[0], pt[1])
        cr.close_path()
        fill = cairo.LinearGradient(0, top_pad, 0, bottom)
        fill.add_color_stop_rgba(0.0, 1.0, 0.3, 0.3, 0.18)
        fill.add_color_stop_rgba(1.0, 0.3, 0.3, 1.0, 0.18)
        cr.set_source(fill)
        cr.fill()

        # Courbe max (rouge)
        cr.new_path()
        trace_curve(max_pts)
        cr.set_line_width(2.5)
        cr.set_line_cap(1)
        cr.set_line_join(1)
        cr.set_source_rgba(0.9, 0.2, 0.2, 1.0)
        cr.stroke()

        # Courbe min (bleu)
        cr.new_path()
        trace_curve(min_pts)
        cr.set_line_width(2.5)
        cr.set_line_cap(1)
        cr.set_line_join(1)
        cr.set_source_rgba(0.2, 0.4, 0.9, 1.0)
        cr.stroke()

        # Points max (rouge)
        cr.set_source_rgba(0.9, 0.2, 0.2, 1.0)
        for x, y in max_pts:
            cr.arc(x, y, 3.0, 0, 2 * 3.14159)
            cr.fill()

        # Points min (bleu)
        cr.set_source_rgba(0.2, 0.4, 0.9, 1.0)
        for x, y in min_pts:
            cr.arc(x, y, 3.0, 0, 2 * 3.14159)
            cr.fill()

        # ---- Climat modélisé : graphique en barres + rose des vents -----------

    def _climat_stats(self, history: dict | None) -> dict:
        """Calcule les statistiques climatiques à partir de l'historique archive."""
        stats = {
            "soleil": 0,
            "brouillard": 0,
            "ciel_variable": 0,
            "plafond": 0,
            "pluie_mm": 0.0,
            "jours_secs": 0,
            "jours_humides": 0,
            "vents": [0.0] * 16,  # 16 rose des vents (22.5° chacun), valeur = vitesse max
            "nb_jours": 0,
        }
        if not history:
            return stats
        daily = history.get("daily") or {}
        codes = daily.get("weather_code") or []
        precip = daily.get("precipitation_sum") or []
        wdir = daily.get("winddirection_10m_dominant") or []
        wspd = daily.get("windspeed_10m_max") or []
        n = len(codes)
        stats["nb_jours"] = n
        for i in range(n):
            code = codes[i] if i < len(codes) else 3
            p = precip[i] if i < len(precip) else 0.0
            p = p if p is not None else 0.0
            if code in (0, 1):
                stats["soleil"] += 1
            elif code in (45, 48):
                stats["brouillard"] += 1
            elif code == 2:
                stats["ciel_variable"] += 1
            elif code == 3:
                stats["plafond"] += 1
            stats["pluie_mm"] += p
            if p > 0:
                stats["jours_humides"] += 1
            else:
                stats["jours_secs"] += 1
            # Rose des vents : direction dominante en degrés
            if i < len(wdir) and wdir[i] is not None:
                d = float(wdir[i])
                sector = int(((d + 11.25) % 360) / 22.5) % 16
                v = wspd[i] if i < len(wspd) and wspd[i] is not None else 0.0
                stats["vents"][sector] = max(stats["vents"][sector], v)
        return stats

    def _render_bloc_climat(self, container, history: dict | None) -> None:
        """Affiche le climat modélisé : graphique en barres + rose des vents."""
        stats = self._climat_stats(history)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_hexpand(True)
        box.set_vexpand(True)

        title = Gtk.Label(label="Climat modélisé (historique Open-Meteo)", xalign=0)
        title.add_css_class("title")
        box.append(title)

        if stats["nb_jours"] == 0:
            box.append(self._label("Aucune donnée historique disponible.", "dim-label"))
            container.append(box)
            return

        # ---------- Graphique en barres ----------
        bar_label = Gtk.Label(label="Jours par type de ciel / précipitations", xalign=0)
        bar_label.add_css_class("subtitle-1")
        box.append(bar_label)

        bar_area = Gtk.DrawingArea()
        bar_area.set_hexpand(True)
        bar_area.set_vexpand(True)
        bar_area.set_size_request(-1, 260)
        bar_area.set_draw_func(self._draw_climat_bars, stats)
        box.append(bar_area)

        # ---------- Rose des vents ----------
        rose_label = Gtk.Label(label="Rose des vents (direction dominante)", xalign=0)
        rose_label.add_css_class("subtitle-1")
        box.append(rose_label)

        rose_area = Gtk.DrawingArea()
        rose_area.set_hexpand(True)
        rose_area.set_vexpand(True)
        rose_area.set_size_request(-1, 260)
        rose_area.set_draw_func(self._draw_wind_rose, stats)
        box.append(rose_area)

        # ---------- Résumé texte ----------
        resume = (
            f"{stats['nb_jours']} jours · "
            f"Soleil {stats['soleil']} · Brouillard {stats['brouillard']} · "
            f"Ciel variable {stats['ciel_variable']} · Plafond {stats['plafond']} · "
            f"Pluie {stats['pluie_mm']:.0f} mm · "
            f"Secs {stats['jours_secs']} / Humides {stats['jours_humides']}"
        )
        sum_label = Gtk.Label(label=resume, xalign=0)
        sum_label.add_css_class("dim-label")
        box.append(sum_label)

        container.append(box)

    def _draw_climat_bars(self, area, cr, width, height, stats) -> None:
        """Dessine le graphique en barres du climat (Cairo)."""
        import math
        padding = 40
        top = 20
        bottom = height - 40
        left = padding
        right = width - padding

        series = [
            ("Soleil", stats["soleil"], "#F5C518"),
            ("Brouillard", stats["brouillard"], "#B0BEC5"),
            ("Ciel variable", stats["ciel_variable"], "#90CAF9"),
            ("Plafond", stats["plafond"], "#78909C"),
            ("Jours secs", stats["jours_secs"], "#4CAF50"),
            ("Jours humides", stats["jours_humides"], "#2196F3"),
        ]
        # Pluie en mm ajoutée comme valeur à part (échelle différente)
        pluie_val = int(round(stats["pluie_mm"]))
        series.append(("Pluie (mm)", pluie_val, "#FF7043"))

        max_val = max((v for _, v, _ in series), default=0)
        if max_val == 0:
            max_val = 1

        n = len(series)
        bar_w = (right - left) / n * 0.6
        gap = (right - left) / n * 0.4

        cr.set_source_rgba(0.2, 0.2, 0.2, 0.6)
        cr.select_font_face("Sans", 0, 1)
        cr.set_font_size(10)

        for i, (label, val, color_hex) in enumerate(series):
            x = left + i * (bar_w + gap) + gap / 2
            h = (val / max_val) * (bottom - top - 20)
            y = bottom - h

            # Couleur
            r, g, b = self._hex_to_rgb(color_hex)
            cr.set_source_rgba(r, g, b, 0.85)
            cr.rectangle(x, y, bar_w, h)
            cr.fill()

            # Contour
            cr.set_source_rgba(0, 0, 0, 0.25)
            cr.set_line_width(1)
            cr.rectangle(x, y, bar_w, h)
            cr.stroke()

            # Valeur au-dessus
            cr.set_source_rgba(0.2, 0.2, 0.2, 0.9)
            cr.move_to(x + bar_w / 2 - 6, y - 8)
            cr.show_text(str(val))

            # Label en bas (tourné)
            cr.save()
            cr.translate(x + bar_w / 2, bottom + 14)
            cr.rotate(-math.pi / 4)
            cr.move_to(0, 0)
            cr.show_text(label)
            cr.restore()

        # Axe Y
        cr.set_source_rgba(0.4, 0.4, 0.4, 0.8)
        cr.set_line_width(1)
        cr.move_to(left, top)
        cr.line_to(left, bottom)
        cr.stroke()

    def _draw_wind_rose(self, area, cr, width, height, stats) -> None:
        """Dessine une rose des vents simplifiée (Cairo)."""
        import math
        cx = width / 2
        cy = height / 2
        radius = min(width, height) / 2 - 30

        max_wind = max(stats["vents"], default=0)
        if max_wind == 0:
            max_wind = 1

        directions = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                      "S", "SSO", "SO", "OSO", "O", "ONO", "NO", "NNO"]

        # Fond des secteurs
        for i in range(16):
            angle = i * 22.5 * math.pi / 180
            v = stats["vents"][i]
            intensity = v / max_wind if max_wind > 0 else 0
            cr.set_source_rgba(0.15, 0.55, 0.85, 0.25 + 0.5 * intensity)
            cr.move_to(cx, cy)
            cr.arc(cx, cy, radius, angle - 11.25 * math.pi / 180, angle + 11.25 * math.pi / 180)
            cr.close_path()
            cr.fill()

        # Contours des secteurs
        cr.set_source_rgba(0.3, 0.3, 0.3, 0.5)
        cr.set_line_width(1)
        for i in range(16):
            angle = i * 22.5 * math.pi / 180
            cr.move_to(cx, cy)
            cr.line_to(
                cx + radius * math.cos(angle - 11.25 * math.pi / 180),
                cy + radius * math.sin(angle - 11.25 * math.pi / 180),
            )
            cr.line_to(
                cx + radius * math.cos(angle + 11.25 * math.pi / 180),
                cy + radius * math.sin(angle + 11.25 * math.pi / 180),
            )
            cr.close_path()
            cr.stroke()

        # Aiguilles / barres radiales selon intensité
        for i in range(16):
            angle = i * 22.5 * math.pi / 180
            v = stats["vents"][i]
            rlen = (v / max_wind) * radius * 0.8 if max_wind > 0 else 0
            cr.set_source_rgba(0.1, 0.4, 0.7, 0.9)
            cr.set_line_width(4)
            cr.move_to(cx, cy)
            cr.line_to(cx + rlen * math.cos(angle), cy + rlen * math.sin(angle))
            cr.stroke()

        # Étiquettes cardinales
        cr.set_source_rgba(0.2, 0.2, 0.2, 0.9)
        cr.select_font_face("Sans", 0, 1)
        cr.set_font_size(11)
        for i, label in enumerate(directions):
            angle = i * 22.5 * math.pi / 180
            lx = cx + (radius + 22) * math.cos(angle)
            ly = cy + (radius + 22) * math.sin(angle)
            ext = cr.text_extents(label)
            cr.move_to(lx - ext.width / 2, ly + ext.height / 4)
            cr.show_text(label)

        # Cercle extérieur
        cr.set_source_rgba(0.4, 0.4, 0.4, 0.6)
        cr.set_line_width(2)
        cr.arc(cx, cy, radius, 0, 2 * math.pi)
        cr.stroke()

    @staticmethod
    def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
        hex_color = hex_color.lstrip("#")
        return tuple(int(hex_color[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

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
                exc_text = str(exc)
                if on_error is not None:
                    GLib.idle_add(on_error)
                elif error_msg:
                    GLib.idle_add(lambda: self._toast(f"{error_msg} ({exc_text})"))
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
        tmaxs = daily.get("temperature_2m_max") or []
        self._daily_chart_values = []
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
            prob = probs[i] if i < len(probs) and probs[i] is not None else 0
            box.append(self._label(f"{prob}%", "day-precip", align_center=True))
            box.append(self._weather_image(codes[i] if i < len(codes) else 3, False, 18))
            # Clic sur la journée : popup détail quotidien (graphique horaire)
            click = Gtk.GestureClick()
            click.connect("pressed", lambda _g, _n, _x, _y, i=i, f=self.data: self._show_day_detail_popover(box, i, f))
            box.add_controller(click)

            self.daily_box.append(box)
            # Collecter les températures max et min pour le graphique
            tmax = tmaxs[i] if i < len(tmaxs) else None
            tmins = daily.get("temperature_2m_min") or []
            tmin = tmins[i] if i < len(tmins) else None
            self._daily_chart_values.append(float(tmax) if tmax is not None else 0.0)
            self._daily_chart_mins.append(float(tmin) if tmin is not None else 0.0)

        # Redessiner le graphique des max quotidiens
        if self.daily_chart is not None:
            self.daily_chart.set_size_request(max(64, len(times) * 88), 80)
            self.daily_chart.queue_draw()

    def _render_hourly(self, hourly: dict) -> None:
        self._clear(self.hourly_box)
        items = weather.upcoming_hours(hourly, limit=24)
        values: list[int] = []
        daily = self.data.get("daily") if self.data else {}
        times_daily = (daily or {}).get("time") or []
        for item in items:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            box.set_size_request(64, -1)
            box.append(self._label(item["time"].strftime("%H:%M"), "hour-time", align_center=True))
            box.append(self._weather_image(item["code"] or 3, item["is_day"], 22))
            # Clic : ouvrir le détail du jour correspondant
            day_str = item["time"].strftime("%Y-%m-%d")
            day_index = None
            for di, dt in enumerate(times_daily):
                if dt == day_str:
                    day_index = di
                    break
            if day_index is not None:
                click = Gtk.GestureClick()
                click.connect("pressed", lambda _g, _n, _x, _y, di=day_index, f=self.data: self._show_day_detail_popover(box, di, f))
                box.add_controller(click)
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
        """Mini-courbe façon prévisions horaires (ligne + dégradé)."""
        area = Gtk.DrawingArea()
        area.set_size_request(72, 40)
        vals = [v for v in (value, value2) if v is not None]
        if len(vals) < 2:
            return area

        def draw(_area, cr, width, height, _data):
            all_vals = [v for v in (value, value2) if v is not None]
            vmin, vmax = min(all_vals), max(all_vals)
            span = (vmax - vmin) or 1.0
            top_pad, bottom_pad = 6.0, 6.0
            # Deux points : min à gauche, max à droite
            x0 = 8.0
            x1 = width - 8.0
            y0 = top_pad + (1.0 - (value2 - vmin) / span) * (height - top_pad - bottom_pad)
            y1 = top_pad + (1.0 - (value - vmin) / span) * (height - top_pad - bottom_pad)
            points = [(x0, y0), (x1, y1)]

            # Remplissage dégradé sous la courbe
            bottom = height - bottom_pad + 2
            cr.new_path()
            cr.move_to(points[0][0], points[0][1])
            cr.line_to(points[1][0], points[1][1])
            cr.line_to(points[1][0], bottom)
            cr.line_to(points[0][0], bottom)
            cr.close_path()
            fill = cairo.LinearGradient(0, top_pad, 0, bottom)
            ar, ag, ab = self._accent_rgba(_area)
            fill.add_color_stop_rgba(0.0, ar, ag, ab, 0.32)
            fill.add_color_stop_rgba(1.0, ar, ag, ab, 0.0)
            cr.set_source(fill)
            cr.fill()

            # Courbe
            cr.new_path()
            cr.move_to(points[0][0], points[0][1])
            cr.line_to(points[1][0], points[1][1])
            cr.set_line_width(2.5)
            cr.set_line_cap(1)
            cr.set_source_rgba(ar, ag, ab, 1.0)
            cr.stroke()

            # Points
            cr.set_source_rgba(ar, ag, ab, 1.0)
            for x, y in points:
                cr.arc(x, y, 3.0, 0, 2 * 3.14159)
                cr.fill()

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
