"""Fond météo animé pour Gnomy Weather (dessin Caire, palettes par condition).

Inspiré des fonds animés de GNOME Weather / KDE Weather : dégradé selon
la condition actuelle avec transitions douces, effets (soleil, pluie,
neige, étoiles, brouillard, flash d'orage). Le widget reste un simple
GtkDrawingArea en arrière-plan du contenu.
"""
from __future__ import annotations

import math

import cairo
import gi
gi.require_foreign("cairo")
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402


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
        # Clipping aux angles arrondis (correspond au border-radius des
        # .city-row / .city-row-content) pour que le fond animé ne déborde
        # pas des coins des cartes de ville.
        radius = 12.0
        cr.new_sub_path()
        cr.arc(radius, radius, radius, math.pi, 1.5 * math.pi)
        cr.arc(width - radius, radius, radius, 1.5 * math.pi, 2 * math.pi)
        cr.arc(width - radius, height - radius, radius, 0, 0.5 * math.pi)
        cr.arc(radius, height - radius, radius, 0.5 * math.pi, math.pi)
        cr.close_path()
        cr.clip()

        t = GLib.get_monotonic_time() / 1_000_000.0
        top, bottom = self._palette_now()
        # Adaptation de la couleur du texte à la luminosité du fond
        luminance = sum(0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
                        for c in (top, bottom)) / 2
        is_light = luminance >= 0.60
        if self._on_luminance is not None and is_light != self._is_light:
            self._is_light = is_light
            self._on_luminance(is_light)

        gradient = cairo.LinearGradient(0, 0, 0, height)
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
        glow = cairo.RadialGradient(cx, cy, 10, cx, cy, radius)
        glow.add_color_stop_rgba(0.0, 1.0, 0.85, 0.45, 1.0)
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
