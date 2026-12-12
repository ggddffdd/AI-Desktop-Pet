"""Resource based pet renderer with SVG and transparent GIF support.

The original SVG artwork remains the default and the fallback.  A pet folder
can additionally provide ``gif/<state>.gif`` files and a transparent
``pet.png`` base image.  GIF frames are painted by the existing 40 ms desktop
pet timer, so the rest of the window code does not need to know about QMovie.
"""
import math
import os

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImageReader,
    QMovie,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer

from . import config as cfg
from . import skins


ANIMATED_STATES = ("idle", "wave", "happy", "sleep", "think")

# Existing window states -> package animation names.  The extra names let
# future states (for example wave/sleep) use the same loader without special
# cases in PetWindow.
_STATE_ASSET = {
    "idle": "idle",
    "hover": "idle",
    "pressed": "idle",
    "happy": "happy",
    "success": "happy",
    "thinking": "think",
    "listening": "idle",
    "error": "idle",
    "talk": "idle",
    "wave": "wave",
    "sleep": "sleep",
}


class PetArtwork:
    """Loads optional SVG or raster artwork for ``pets/<name>/``.

    Resolution order:
    1. ``pet.svg`` (existing SVG pets, including xuegao)
    2. ``gif/<state>.gif`` and/or ``pet.png`` (new raster pets)
    3. built-in corgi fallback
    """

    def __init__(self, name="xuegao"):
        self.name = name
        self.renderer = None
        self.static_pixmap = QPixmap()
        self._animation_paths = {}
        self._movies = {}
        self._first_frames = {}
        self._paused = False
        self.raster = False

        svg_path = skins.resolve_pet_asset(name, "pet.svg")
        if os.path.isfile(svg_path):
            renderer = QSvgRenderer(svg_path)
            if renderer.isValid():
                self.renderer = renderer

        if self.renderer is not None:
            return

        # A raster pack can still be useful while only the base image exists.
        for filename in ("pet.png", "base.png"):
            path = skins.resolve_pet_asset(name, filename)
            if os.path.isfile(path):
                pixmap = QPixmap(path)
                if not pixmap.isNull():
                    self.static_pixmap = pixmap
                    break

        gif_dir = skins.resolve_pet_asset(name, "gif")
        if os.path.isdir(gif_dir):
            for state in ANIMATED_STATES:
                path = os.path.join(gif_dir, state + ".gif")
                if os.path.isfile(path) and QImageReader(path).canRead():
                    self._animation_paths[state] = path

        self.raster = bool(self.static_pixmap or self._animation_paths)

    def has_animation(self, state):
        """Return True only when that named transition has a usable GIF."""
        return state in self._animation_paths

    def resolved_animation(self, state):
        """Map a window state to an available animation, or return None."""
        asset = _STATE_ASSET.get(state, "idle")
        if asset in self._animation_paths:
            return asset
        if "idle" in self._animation_paths:
            return "idle"
        return None

    def draw(self, painter, size, state="idle", blink=False, t=0):
        s = size
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self.raster:
            # The GIF already supplies its own breathing/waving motion.
            # Only add a tiny press cue; SVG breathing is not applied twice.
            if state == "pressed":
                painter.translate(s / 2, s / 2)
                painter.scale(.985, .985)
                painter.translate(-s / 2, -s / 2)
            self._draw_raster(painter, s, state)
            painter.restore()
        else:
            if state in ("happy", "success"):
                bounce = -abs(math.sin(t * .25)) * s * .035
                scale = 1.0 + math.sin(t * .25) * .012
            elif state == "pressed":
                bounce = s * .018
                scale = .985
            else:
                bounce = math.sin(t * .06) * s * (.015 if state == "hover" else .012)
                scale = 1.0 + math.sin(t * .045) * (.009 if state == "hover" else .006)
            painter.translate(s / 2, s / 2 + bounce)
            painter.scale(scale, scale)
            if state == "hover":
                painter.rotate(math.sin(t * .10) * .7)
            painter.translate(-s / 2, -s / 2)
            if self.renderer:
                self.renderer.render(painter, QRectF(s * .02, s * .02, s * .96, s * .96))
                if blink:
                    _draw_svg_blink(painter, s)
            else:
                _draw_fallback(painter, s, blink)
            painter.restore()

        # GIF artwork already conveys the state.  The SVG-only badges use
        # emoji/symbol fonts that are not guaranteed on every Windows setup,
        # so do not paint them over the raster pet.
        if not self.raster:
            _draw_state(painter, s, state, t)

    def _draw_raster(self, painter, s, state):
        target = QRectF(s * .02, s * .02, s * .96, s * .96)
        asset = self.resolved_animation(state)
        if asset:
            movie = self._movie_for(asset)
            if movie is not None:
                pixmap = movie.currentPixmap()
                if pixmap.isNull():
                    pixmap = self._first_frame(asset)
                if not pixmap.isNull():
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                    painter.drawPixmap(_fit_rect(pixmap, target), pixmap, QRectF(pixmap.rect()))
                    return
        if not self.static_pixmap.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(
                _fit_rect(self.static_pixmap, target),
                self.static_pixmap,
                QRectF(self.static_pixmap.rect()),
            )

    def _movie_for(self, asset):
        movie = self._movies.get(asset)
        if movie is not None:
            if self._paused:
                # v1.0.29：空闲/睡觉时暂停 GIF，省掉看不见的逐帧解码。
                if movie.state() != QMovie.MovieState.Paused:
                    movie.setPaused(True)
            elif movie.state() != QMovie.MovieState.Running:
                movie.start()
            return movie

        path = self._animation_paths.get(asset)
        if not path:
            return None
        movie = QMovie(path)
        if not movie.isValid():
            return None
        movie.setCacheMode(QMovie.CacheMode.CacheAll)
        movie.start()
        if self._paused:
            movie.setPaused(True)
        self._movies[asset] = movie
        return movie

    def set_paused(self, paused):
        """暂停/恢复所有 GIF；暂停后仍能画出当前帧（不是黑屏）。"""
        self._paused = bool(paused)
        for movie in self._movies.values():
            try:
                if self._paused:
                    movie.setPaused(True)
                elif movie.state() == QMovie.MovieState.Paused:
                    movie.setPaused(False)
            except Exception:
                continue

    def _first_frame(self, asset):
        if asset in self._first_frames:
            return self._first_frames[asset]
        path = self._animation_paths.get(asset)
        if not path:
            return QPixmap()
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        image = reader.read()
        pixmap = QPixmap.fromImage(image) if not image.isNull() else QPixmap()
        self._first_frames[asset] = pixmap
        return pixmap


def _fit_rect(pixmap, target):
    """Aspect-fit ``pixmap`` inside ``target``: no stretching, centered
    horizontally, anchored to the bottom edge (the pet "stands" on the
    bottom).  Square artwork (shuaige) fills the box exactly as before."""
    pw = pixmap.width()
    ph = pixmap.height()
    if pw <= 0 or ph <= 0:
        return target
    scale = min(target.width() / pw, target.height() / ph)
    w = pw * scale
    h = ph * scale
    x = target.left() + (target.width() - w) / 2
    y = target.bottom() - h
    return QRectF(x, y, w, h)


def _draw_fallback(p, s, blink):
    """A simple, clean corgi silhouette if the resource pack is missing."""
    cx = s / 2
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#D98B45"))
    p.drawEllipse(QRectF(cx-s*.31, s*.42, s*.62, s*.49))
    # Ears and head
    p.drawRoundedRect(QRectF(cx-s*.30,s*.08,s*.18,s*.34),s*.07,s*.07)
    p.drawRoundedRect(QRectF(cx+s*.12,s*.08,s*.18,s*.34),s*.07,s*.07)
    p.drawEllipse(QRectF(cx-s*.34,s*.14,s*.68,s*.50))
    p.setBrush(QColor("#FFF1D9"))
    p.drawEllipse(QRectF(cx-s*.24,s*.31,s*.48,s*.30))
    p.setBrush(QColor("#392C2A"))
    for ex in (cx-s*.14,cx+s*.14):
        if blink:
            p.setPen(QPen(QColor("#392C2A"), max(2, s * .018), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(int(ex-s*.035),int(s*.30),int(ex+s*.035),int(s*.30))
            p.setPen(Qt.PenStyle.NoPen)
        else:
            p.drawEllipse(QRectF(ex-s*.035,s*.27,s*.07,s*.08))
    p.setBrush(QColor("#392C2A"))
    p.drawEllipse(QRectF(cx-s*.045,s*.385,s*.09,s*.06))
    p.setBrush(QColor("#FFF1D9"))
    p.drawEllipse(QRectF(cx-s*.045,s*.50,s*.09,s*.07))


def _draw_svg_blink(p, s):
    """Close the SVG corgi's eyes with a quick cream-colored lid overlay."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#FFF5E4"))
    p.setPen(Qt.PenStyle.NoPen)
    scale = s * .96 / 256
    for eye_x in (94, 162):
        x = s * .02 + eye_x * scale
        y = s * .02 + 101 * scale
        p.drawRoundedRect(QRectF(x - 7 * scale, y - 3 * scale, 14 * scale, 6 * scale), 3 * scale, 3 * scale)
    p.setPen(QPen(QColor("#49332E"), max(1.0, s * .014), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for eye_x in (94, 162):
        x = s * .02 + eye_x * scale
        y = s * .02 + 101 * scale
        p.drawLine(int(x - 5 * scale), int(y), int(x + 5 * scale), int(y))
    p.restore()


def _draw_state(p, s, state, t):
    labels = {
        "listening": "●", "thinking": "···", "success": "✓", "error": "!", "talk": "♪",
        "happy": "♥", "hover": "✦",
    }
    if state not in labels:
        return
    color = {"listening": "#E85D75", "thinking": "#7185D8", "success": "#42A879", "error": "#D45B51", "talk": "#7185D8"}.get(state, "#7185D8")
    r = s * .19
    x, y = s * .70, s * .04
    p.save()
    if state == "happy":
        p.setPen(QColor("#E76D78"))
        font = QFont("Segoe UI Emoji", max(11, int(s * .14)))
        p.setFont(font)
        bob = math.sin(t * .25) * s * .025
        p.drawText(QRectF(s * .68, s * .10 + bob, s * .22, s * .24), Qt.AlignmentFlag.AlignCenter, "♥")
        p.restore()
        return
    if state == "hover":
        p.setPen(QColor("#D7A821"))
        font = QFont("Segoe UI", max(9, int(s * .09)), QFont.Weight.Bold)
        p.setFont(font)
        p.drawText(QRectF(s * .72, s * .08, s * .2, s * .2), Qt.AlignmentFlag.AlignCenter, "✦")
        p.restore()
        return
    p.setPen(QPen(QColor("#FFFFFF"), s*.012))
    p.setBrush(QBrush(QColor(color)))
    p.drawEllipse(QRectF(x,y,r,r))
    font = QFont("Segoe UI", max(9, int(s*.105)), QFont.Weight.Bold)
    p.setFont(font)
    p.setPen(QColor("#FFFFFF"))
    p.drawText(QRectF(x,y,r,r), Qt.AlignmentFlag.AlignCenter, labels[state])
    if state == "listening":
        p.setPen(QPen(QColor(color), max(1,s*.009)))
        pulse = s * (.24 + .025 * math.sin(t*.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(x-(pulse-r)/2,y-(pulse-r)/2,pulse,pulse))
    p.restore()


def _get_artwork(name):
    artwork = getattr(draw, "_artwork", None)
    if artwork is None or artwork.name != name:
        artwork = PetArtwork(name)
        draw._artwork = artwork
    return artwork


def reload_artwork(name):
    """Drop the cached artwork so the next draw rebuilds it (skin switch)."""
    draw._artwork = PetArtwork(name)
    return draw._artwork


def available(name):
    """True when pets/<name>/ contains usable artwork (svg/png/gif)."""
    if not name:
        return False
    artwork = getattr(draw, "_artwork", None)
    if artwork is not None and artwork.name == name:
        return bool(artwork.renderer or artwork.raster)
    probe = PetArtwork(name)
    return bool(probe.renderer or probe.raster)


def supports_animation(name, state):
    """Whether a pet provides the named GIF transition."""
    return _get_artwork(name).has_animation(state)


def set_paused(name, paused):
    """暂停/恢复某只宠物的 GIF 动画（v1.0.29：空闲、睡觉时降帧用）。"""
    _get_artwork(name).set_paused(paused)


def draw(p, size, state="idle", blink=False, t=0, name="xuegao"):
    # Keep the original public function signature for PetWindow.
    artwork = _get_artwork(name)
    artwork.draw(p, size, state, blink, t)
