"""The arm with OpenGL, into an image (docs/decisions/0031).

PyQt5 of Ubuntu comes without the OpenGL functions, and no other binding is in the Docker image, so the few that are
needed (fixed pipeline, OpenGL 2.1) are called through ctypes. Everything is drawn off screen and comes back as a QImage:
the widgets stay ordinary QPainter widgets, and where there is no OpenGL they draw as before. GUI thread only.
"""

import ctypes

import numpy as np

from .arm_detail import VERTEX
from .qt import QtGui

SAMPLES = 8
_COLOR, _DEPTH, _TRIANGLES, _FLOAT, _UBYTE = 0x4000, 0x100, 4, 0x1406, 0x1401
_ARRAY_BUFFER, _STATIC = 0x8892, 0x88E4
_VERTEX_ARRAY, _NORMAL_ARRAY, _COLOR_ARRAY = 0x8074, 0x8075, 0x8076
_DEPTH_TEST, _LIGHTING, _LIGHT0, _COLOR_MATERIAL, _NORMALIZE = 0x0B71, 0x0B50, 0x4000, 0x0B57, 0x0BA1
_PROJECTION, _MODELVIEW, _MULTISAMPLE = 0x1701, 0x1700, 0x809D
_AMBIENT, _DIFFUSE, _SPECULAR, _POSITION, _SHININESS = 0x1200, 0x1201, 0x1202, 0x1203, 0x1601
_FRONT_AND_BACK, _AMBIENT_AND_DIFFUSE, _TWO_SIDE, _MODEL_AMBIENT = 0x0408, 0x1602, 0x0B52, 0x0B53

I, U, F, P = ctypes.c_int, ctypes.c_uint, ctypes.c_float, ctypes.c_void_p
_SIGNATURES = {
    "glViewport": (I, I, I, I), "glClearColor": (F, F, F, F), "glClear": (U,), "glEnable": (U,), "glDisable": (U,),
    "glMatrixMode": (U,), "glLoadMatrixf": (P,), "glLoadIdentity": (), "glLightfv": (U, U, P), "glLightModeli": (U, I),
    "glLightModelfv": (U, P), "glColorMaterial": (U, U), "glMaterialfv": (U, U, P), "glMaterialf": (U, U, F),
    "glEnableClientState": (U,), "glDisableClientState": (U,), "glVertexPointer": (I, U, I, P),
    "glNormalPointer": (U, I, P), "glColorPointer": (I, U, I, P), "glDrawArrays": (U, I, I), "glColor4f": (F, F, F, F),
    "glGenBuffers": (I, P), "glBindBuffer": (U, U), "glBufferData": (U, ctypes.c_ssize_t, P, U), "glFinish": (),
    "glGetError": (), "glGetString": (U,),
}


def _floats(values):
    flat = np.asarray(values, dtype=np.float32).reshape(-1)
    return (ctypes.c_float * len(flat))(*flat.tolist())


class GLRenderer:
    _shared, _tried = None, False

    @classmethod
    def get(cls):
        """The one renderer of the program, or None where OpenGL does not work."""
        if not cls._tried:
            cls._tried = True
            try:
                cls._shared = cls()
            except Exception:                           # no GLX, no driver, too old: QPainter draws
                cls._shared = None
        return cls._shared

    @classmethod
    def give_up(cls):
        cls._shared = None

    def __init__(self):
        wanted = QtGui.QSurfaceFormat()
        wanted.setRenderableType(QtGui.QSurfaceFormat.OpenGL)
        wanted.setVersion(2, 1)
        wanted.setDepthBufferSize(24)
        self._context = QtGui.QOpenGLContext()
        self._context.setFormat(wanted)
        if not self._context.create():
            raise RuntimeError("no OpenGL context")
        self._surface = QtGui.QOffscreenSurface()
        self._surface.setFormat(self._context.format())
        self._surface.create()
        self._bind()
        lib = None
        for name, arguments in _SIGNATURES.items():
            address = self._context.getProcAddress(name.encode())
            result = {"glGetError": U, "glGetString": ctypes.c_char_p}.get(name)
            if address:
                function = ctypes.CFUNCTYPE(result, *arguments)(int(address))
            else:                                       # the oldest ones may only be exported by the library
                lib = lib or ctypes.CDLL("libGL.so.1")
                function = getattr(lib, name)
                function.restype, function.argtypes = result, arguments
            setattr(self, name, function)
        self.name = (self.glGetString(0x1F01) or b"").decode(errors="replace")
        self._meshes, self._buffers, self._fbo = None, {}, None
        self._context.doneCurrent()

    def _bind(self):
        if not self._context.makeCurrent(self._surface):
            raise RuntimeError("OpenGL context cannot be used")

    def upload(self, meshes: dict):
        """Once: {link: VERTEX array}."""
        if meshes is self._meshes:
            return
        self._bind()
        for link, data in meshes.items():
            number = ctypes.c_uint()
            self.glGenBuffers(1, ctypes.byref(number))
            self.glBindBuffer(_ARRAY_BUFFER, number.value)
            data = np.ascontiguousarray(data)
            self.glBufferData(_ARRAY_BUFFER, data.nbytes, data.ctypes.data, _STATIC)
            self._buffers[link] = number.value, len(data)
        self.glBindBuffer(_ARRAY_BUFFER, 0)
        if self.glGetError():
            raise RuntimeError("OpenGL: the meshes did not fit")
        self._meshes = meshes
        self._context.doneCurrent()

    def _target(self, w, h):
        if self._fbo is None or (self._fbo.width(), self._fbo.height()) != (w, h):
            form = QtGui.QOpenGLFramebufferObjectFormat()
            form.setAttachment(QtGui.QOpenGLFramebufferObject.CombinedDepthStencil)
            form.setSamples(SAMPLES)
            self._fbo = QtGui.QOpenGLFramebufferObject(w, h, form)
            if not self._fbo.isValid():
                raise RuntimeError("OpenGL: no framebuffer")

    def render(self, w, h, ratio, poses: dict, turn, middle, scale, shift_y, background, tint=()) -> QtGui.QImage:
        """w, h: pixels of the widget, ratio: screen pixels per pixel. turn: rows right, up, away. scale: pixels per
        metre; shift_y: the middle is this much below the centre. tint: (links, (r, g, b), how much)."""
        W, H = max(1, round(w * ratio)), max(1, round(h * ratio))
        self._bind()
        self._target(W, H)
        self._fbo.bind()
        self.glViewport(0, 0, W, H)
        self.glClearColor(background.redF(), background.greenF(), background.blueF(), 1.0)
        self.glClear(_COLOR | _DEPTH)
        for flag in (_DEPTH_TEST, _LIGHTING, _LIGHT0, _LIGHT0 + 1, _COLOR_MATERIAL, _NORMALIZE, _MULTISAMPLE):
            self.glEnable(flag)
        view = np.eye(4)                                # to the eye: x right, y up, z towards the viewer
        view[:3, :3] = np.array([turn[0], turn[1], -turn[2]])
        view[:3, 3] = -view[:3, :3] @ middle
        depth = 4.0                                     # metres around the middle that are drawn
        project = np.diag([2 * scale / w, 2 * scale / h, -1 / depth, 1.0])
        project[1, 3] = -2 * shift_y / h
        self.glMatrixMode(_PROJECTION)
        self.glLoadMatrixf(_floats(project.T))
        self.glMatrixMode(_MODELVIEW)
        self.glLoadIdentity()                           # the lights stay with the viewer
        for light, place, strength in ((0, (-0.45, 0.75, 0.75, 0.0), 0.62), (1, (0.8, 0.1, 0.5, 0.0), 0.24)):
            self.glLightfv(_LIGHT0 + light, _POSITION, _floats(place))
            self.glLightfv(_LIGHT0 + light, _DIFFUSE, _floats([strength] * 3 + [1]))
            self.glLightfv(_LIGHT0 + light, _AMBIENT, _floats([0, 0, 0, 1]))
            self.glLightfv(_LIGHT0 + light, _SPECULAR, _floats([0.2 * strength] * 3 + [1]))
        self.glLightModelfv(_MODEL_AMBIENT, _floats([0.30, 0.30, 0.32, 1]))
        self.glLightModeli(_TWO_SIDE, 1)
        self.glMaterialfv(_FRONT_AND_BACK, _SPECULAR, _floats([0.6, 0.6, 0.6, 1]))
        self.glMaterialf(_FRONT_AND_BACK, _SHININESS, 28.0)
        self.glColorMaterial(_FRONT_AND_BACK, _AMBIENT_AND_DIFFUSE)
        self.glEnableClientState(_VERTEX_ARRAY)
        self.glEnableClientState(_NORMAL_ARRAY)
        size = VERTEX.itemsize
        for link, (number, count) in self._buffers.items():
            if link not in poses:
                continue
            self.glLoadMatrixf(_floats((view @ poses[link]).T))
            self.glBindBuffer(_ARRAY_BUFFER, number)
            self.glVertexPointer(3, _FLOAT, size, 0)
            self.glNormalPointer(_FLOAT, size, 12)
            if tint and link in tint[0]:
                self.glDisableClientState(_COLOR_ARRAY)
                r, g, b = (c * (0.55 + 0.45 * tint[2]) for c in tint[1])
                self.glColor4f(r, g, b, 1.0)
            else:
                self.glEnableClientState(_COLOR_ARRAY)
                self.glColorPointer(4, _UBYTE, size, 24)
            self.glDrawArrays(_TRIANGLES, 0, count)
        for array in (_VERTEX_ARRAY, _NORMAL_ARRAY, _COLOR_ARRAY):
            self.glDisableClientState(array)
        self.glBindBuffer(_ARRAY_BUFFER, 0)
        error = self.glGetError()
        image = self._fbo.toImage().convertToFormat(QtGui.QImage.Format_RGB32)
        self._fbo.release()
        self._context.doneCurrent()
        if error or image.isNull():
            raise RuntimeError(f"OpenGL error {error}")
        image.setDevicePixelRatio(ratio)
        return image
