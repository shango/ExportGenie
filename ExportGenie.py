"""
ExportGenie.py  v12
Export Genie  -- Export scenes to .ma, .fbx, .abc with auto versioning.

Drag and drop this file into Maya's viewport to install.
Compatible with Maya 2025+.
"""

import datetime
import json
import math
import os
import re
import struct

import numpy as np
import subprocess
import sys
import shutil
import base64
import traceback
from functools import partial

import maya.cmds as cmds
import maya.mel as mel

# PySide6 (Maya 2026+) with PySide2 fallback (Maya 2025 and earlier)
try:
    from PySide6.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QTabWidget, QGroupBox, QScrollArea,
        QCheckBox, QPushButton, QLineEdit, QComboBox, QSpinBox,
        QDoubleSpinBox, QSlider,
        QProgressBar, QTextEdit, QLabel, QMessageBox, QFileDialog,
        QColorDialog, QSizePolicy, QFrame, QApplication, QInputDialog,
    )
    from PySide6.QtCore import (
        Qt, Signal, QSize, QEventLoop, QObject, QEvent)
    from PySide6.QtGui import QColor, QFont, QTextCursor
    from shiboken6 import wrapInstance, isValid as _shiboken_isValid
except ImportError:
    from PySide2.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QTabWidget, QGroupBox, QScrollArea,
        QCheckBox, QPushButton, QLineEdit, QComboBox, QSpinBox,
        QDoubleSpinBox, QSlider,
        QProgressBar, QTextEdit, QLabel, QMessageBox, QFileDialog,
        QColorDialog, QSizePolicy, QFrame, QApplication, QInputDialog,
    )
    from PySide2.QtCore import (
        Qt, Signal, QSize, QEventLoop, QObject, QEvent)
    from PySide2.QtGui import QColor, QFont, QTextCursor
    from shiboken2 import wrapInstance, isValid as _shiboken_isValid
from maya.app.general.mayaMixin import MayaQWidgetDockableMixin
from maya.OpenMayaUI import MQtUtil

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
TOOL_NAME = "ExportGenie"
TOOL_VERSION = "v25_beta-1"
WINDOW_NAME = "multiExportWindow"
WORKSPACE_CONTROL_NAME = "exportGenieWorkspaceControl"
SHELF_BUTTON_LABEL = "ExportGenie"
ICON_FILENAME = "ExportGenie.png"

# Prefix for Script Editor messages  -- includes version for debugging.
LOG_PREFIX = "[ExportGenie {}]".format(TOOL_VERSION)

# Vertical pitch in pixels between stacked HUD burn-in lines, sized for
# the 32px metadata HUD font (see Exporter._build_hud_drawtext).
HUD_LINE_SPACING = 40

# Witness camera (Camera Track + Matchmove QC).  A locked-off side
# camera rendered as a second, HUD-less .mp4 after the main playblast.
# These framing rules are a first pass and are deliberately NOT exposed
# in the UI -- retune them here, not in the tool.
WITNESS_FOCAL_LENGTH = 35.0        # mm
WITNESS_FILM_APERTURE = (1.417, 0.945)   # inches, Maya defaults
WITNESS_ICON_SCALE_FRAC = 0.03     # tracked-camera icon locatorScale as a
                                   # fraction of the witness standoff, so the
                                   # icon reads at distance in a big scene but
                                   # stays small in a small one
WITNESS_ICON_MIN_SCALE = 1.0       # floor so a tiny-scene icon is still
                                   # visible (never larger than proportional)
WITNESS_STICK_HEIGHT_FT = 6.0      # origin measuring stick height (a human-
                                   # height scale gauge). Converted to the
                                   # scene's linear unit at build time (see
                                   # Exporter._witness_stick_height) so it is a
                                   # true 6 ft whether the scene is in cm
                                   # (Maya/Unreal default), inches, metres, ...
                                   # It sits on the ground plane at the origin.
WITNESS_STICK_RADIUS_FRAC = 0.02   # radius as a fraction of height, so the
                                   # pole stays proportionally thin in any unit
WITNESS_FRAME_MARGIN = 1.15        # padding when fitting geo + camera path
                                   # into the pulled-back witness frame
WITNESS_VERTICAL_MARGIN = 1.35     # extra vertical padding (top + bottom):
                                   # the render is usually wider than the
                                   # witness film back, so the true vertical
                                   # FOV is tighter than the film aperture
                                   # implies -- without this the scene top
                                   # kisses / clips the frame edge
CAMERA_SCALE_TOLERANCE = 1e-3      # how far a camera's scale may drift from
                                   # 1.0 before the QC movie calls it scaled.
                                   # Loose enough to absorb float error in the
                                   # world-matrix decomposition
WITNESS_STANDOFF_GEO_KEYWORDS = ("genhuman", "genman", "lineup")
SCENE_LINEAR_UNIT = "cm"           # studio standard; any other unit warns
GENHUMAN_MESH_NAME = "GenHuman_body_mesh"   # scale reference, any namespace
EXPORT_FOLDER_SUFFIX = "prePro3d"         # <shot>_<plate>_prePro3d, unversioned
GENHUMAN_HEIGHT_RANGE_CM = (140.0, 210.0)   # plausible standing height; a
                                   # GenHuman outside this on the start
                                   # frame means the rig or the track has
                                   # been scaled to fit the other
                                   # Camera Track only: when set, ONLY assigned
                                   # geo whose DAG path contains one of these
                                   # drives the standoff (plus the camera path
                                   # and the measuring stick, always). Other
                                   # assigned geo still renders -- it just does
                                   # not push the witness camera back
# The witness pass draws its ground as an actual subdivided poly plane
# (wireframe) rather than Maya's viewport grid, which renders unreliably in
# offscreen playblasts. The plane is witness-only: built for the render and
# torn down after, never exported.
WITNESS_GROUND_EXTENT = 8.0        # ground-plane width as a multiple of the
                                   # witness standoff, so it reaches roughly
                                   # the sky-dome extent and, sitting well
                                   # beyond the camera, reads as ground
WITNESS_GROUND_SUBDIV = 160        # subdivisions per side; with the extent
                                   # above this yields ~standoff/20 squares,
                                   # so the wireframe reads as a grid at
                                   # distance (raise for a finer grid)
WITNESS_GROUND_COLOR = (0.8, 0.35, 0.35)   # soft red wireframe for the ground
                                           # plane (per-object draw override)

# Array Cam (Camera Track).  A second .mp4 through the tracked camera with a
# static, scene-axis-aligned lattice of wireframe triangular bipyramids
# placed just in front of it at the start frame, so extra camera motion
# reads as lattice drift. Only the placement comes from the camera.
ARRAY_CAM_COUNT = 10               # bipyramids per row, per column and
                                   # per depth layer (a 10x10x10 lattice)
ARRAY_CAM_DISTANCE_FT = 3.0        # lattice's near face from the camera, in
                                   # real feet (converted to scene units);
                                   # pushed out to 2x the near clip if needed
ARRAY_CAM_SPACING_FT = 6.0         # centre-to-centre spacing on every axis,
                                   # in real feet (a 60 ft cube at 10)
ARRAY_CAM_ITEM_FT = 3.75           # each bipyramid's size, in real feet
ARRAY_CAM_COLOR = (1.0, 0.85, 0.1)  # bright yellow wireframe over the plate

# Skydome backdrop.  If the scene has no sky sphere the exporter builds
# one that encloses the assigned geo and the whole camera path, with
# normals flipped inward so the tracked camera sees it correctly.  The
# camera's image plane is then re-fitted to sit behind the finished dome,
# so the dome reads as a wireframe grid over the plate rather than being
# hidden by it.  The created dome persists in the exported files but is
# hidden from the witness (qc) render.
SKYDOME_NAME = "EG_skydome"
# Definite matches -- a sky-dome name; treated as a dome with no prompt.
# "dome" is one of them, so a bare "dome" and anything ending in it
# ("bg_dome", "geodome") all count.
SKYDOME_NAME_KEYWORDS = ("skydome", "skysphere", "sky_sphere", "sky",
                         "dome")
# Names that only HINT at a dome and are confirmed with the user before
# being treated as one, one popup each. Deliberately empty: the obvious
# candidate, "sphere", matches Maya's default primitive name, and artists
# add spheres for plenty of things that are not backdrops -- prompting on
# every pSphere1 in the scene costs more confusion than it saves. The
# confirmation path stays wired up for any keyword added back here.
SKYDOME_AMBIGUOUS_KEYWORDS = ()
# Tracking-marker / reference geo (SynthEyes "chisel" markers, tracker
# pyramids, etc.) that must never drive the witness QC standoff -- it is
# scattered reference junk, not the scene being reviewed. Matched by the
# same name-keyword idiom as the sky-dome filter.
TRACKING_MARKER_KEYWORDS = ("chisel", "tracker")
SKYDOME_RADIUS_MARGIN = 1.25       # grow the enclosing radius so the dome
                                   # clears the farthest geo / camera / plate
SKYDOME_SUBDIV = 32                # sphere axis/height subdivisions
SKYDOME_GROUND_SKIRT = 0.12        # how far below y=0 the dome's open rim
                                   # is buried, as a fraction of the radius.
                                   # A rim landing EXACTLY on y=0 reads as a
                                   # floating seam: the eye sits above the
                                   # ground, so the rim circle projects below
                                   # the horizon and leaves a band of ground
                                   # (or of nothing, when the ground stops
                                   # short) above it. Hanging a skirt past
                                   # the ground plane hides the seam from any
                                   # camera above it. 0.0 cuts at the equator.
SKYDOME_CHECKBOX_TOOLTIP = (
    "Build a sky dome backdrop enclosing the geo and camera path and\n"
    "include it in the exports. Uncheck to export without one.\n"
    "A dome the artist already made is always left alone.")

# Viewport background forced behind every QC render, so a playblast reads
# the same on any machine instead of inheriting whatever the artist has
# set. These are Maya's factory gradient values -- the soft blue-grey top
# falling to near black that Alt+B returns the viewport to.
QC_BACKGROUND_TOP = (0.535, 0.617, 0.702)
QC_BACKGROUND_BOTTOM = (0.052, 0.052, 0.052)

# The playblast far clip is derived from the camera's fitted far clip (the
# auto-fit and sky-dome passes push it a few units past the farthest object)
# rather than a UI control.
PLAYBLAST_FAR_MARGIN = 10.0        # extra headroom past the farthest object
                                   # so it never sits on the far plane
PLAYBLAST_FAR_FALLBACK = 800000.0  # used only when the camera has no fitted
                                   # far clip (e.g. no geo configured)
# With Bypass Clipping Plane Ctrl on, the far clip is the artist's, so the
# plate can only go this fraction of the way to it. A plate past the far
# plane is clipped away and vanishes from the playblast.
BYPASS_PLATE_FAR_RATIO = 0.99

# Tab identifiers
TAB_CAMERA_TRACK = "camera_track"
TAB_MATCHMOVE = "matchmove"
TAB_FACE_TRACK = "face_track"

# Third-party renderer plugins whose scene nodes should be stripped
# from exported .ma files.  Covers both the case where the plugin
# is loaded (nodes have a real type) and where it isn't (nodes
# appear as "unknown" / "unknownDag").
_THIRDPARTY_RENDERER_PLUGINS = {
    "mtoa",                    # Arnold
    "vrayformaya",             # V-Ray
    "RenderMan_for_Maya",      # RenderMan / Pixar
    "redshift4maya",           # Redshift
    "OctaneRender",            # Octane
    "maxwell",                 # Maxwell
    "Mayatomr",                # Mental Ray (legacy)
    "pgYetiMaya",              # Yeti (fur/grooming)
    "iDeform",                 # iDeform
    "substancenode",           # Substance (3rd-party builds)
}

# Path to the bundled Nuke template. Two flavors:
#  - have_stmaps=True  -> ud_qc_v02_.nk: full undistort/redistort QC pipe,
#    plus the STMap Double-Check and comp-starter sections from
#    MasterQC_templates_v40 (SynthEyes HD copy).
#  - have_stmaps=False -> qc_v01_.nk: minimal raw-plate + alembic + playblast
#    pipe, no STMap branches.
# Resolved lazily so the module loads even if a template is missing.
def _nk_template_path(have_stmaps=True):
    """Return the absolute path to the bundled Nuke template, or None
    if it's not present alongside the plugin."""
    plugin_dir = os.path.dirname(os.path.abspath(__file__))
    fname = "ud_qc_v02_.nk" if have_stmaps else "qc_v01_.nk"
    candidate = os.path.join(plugin_dir, "templates", fname)
    return candidate if os.path.exists(candidate) else None


# Base64-encoded 32x32 RGBA PNG icon (purple-to-cyan gradient with export arrow and badge)
ICON_DATA = (
    "iVBORw0KGgoAAAANSUhEUgAAADIAAAAyCAYAAAAeP4ixAAAACXBIWXMAAAsTAAALEwEAmpwYAAADKUlEQVR4nO2aWUhVURSGP83MyqB5sKigp4oGfSjSigIhyQoi04Kwt16iiYik6CEoeimIaCBooJkgqKC3CsGQBJ8aCRQbLMrANMNG8saG/8LhcK+ec+65527DDxZc9rDO/s+w91qLCwP8/8wBDgG1QBvwU9amtsPAXCxmInAb6AFiHuwuUIBlTAbeeRTgtPfANCziei+L/StL1n8Li+hIskjzTRTKapOM+YpFtLoW1wSsVd9QGWprco19jUVUamcyT2Y3kAtkqf2NrFJtuRrToTkVWEYBMFa/i4C6BK9RnfrQWOt2LTe9fdymr98Q68P6DbH/RUh3LyJMn1XkAAuBHcAFoNzRNwE46hLUrTbTF6dcc7cDC+QzEgYBa4DLQHuCu90AlLkEHZM5BZRprHt+O3AJWK1rhc5woMZHPFUPlCbwU6o+Lz7eAnuBYWGJ2KDgzm9AGD83lskSnSterBWoSkXAYOBswIunw85oTb4wocRFCxYfc9lVrc0zVT6ch4EfMRV+HD+2WEi9H8ffQn4lPgPVjtdiHLAPaAQ6ffrq8iOkOSQBPTrwxshvjg6/ZIlYzIM99SNkk48iQjIzGeESh0+zBT9P0WcnUIJPVgV4Mr9UHVmcwN984AbwO4CAbuAkMJWAmDBhOXBEC2yWU5NTfFHm9wA4od1klGPuaOAgcBqY4mgfqV3xFPAQaJEvI9BkjJ+02VwBDgArgDwixnzMxbp7XY47+kOCSvyeA+lmiApys4ClwE7gmp5QX6+JidfOK2o2T3uGdjHjM3I+hLw9O21LlELupElEA5AdpZD9aRBhvqOZRExxGoSYCn7kZCnxCUuEyXfyyRDHQxSylQyyKCQR5rwZQYZpDEGIOSgzzroQhKzEArKARykKmYQlFAaMaOMJV2RFOS/UBBDxCpiNZWQD9zwKeAHscoTmkYYkXquRja6Q4yPwTJHxHiVXcXIkqF5z+x3jgW3AS1cevhmYrsTLKvKUs5hAcL3+8XAf+JNCDWBeJrbljSnUjGMOa9F5lVHyVf7xWz3pUd5eHaTem26KlN7eBJ6oyv5d1qqN4pwyRKv+1jEAAfgH91gQ3NV/zakAAAAASUVORK5CYII=+48GgAAIABJREFUeJzt3Xm4HWWV7/HfqtpJSLJPJkYj5wRIECRh8EZEBg2TLXCvtHgJl6HjTRSEVlFxpEHpdLdto17EqftRvN3XgTmI4oA0KgmCoRXDmIhgUGYEzHimkJyqdf84IcSQYe9zqvZbtev7eZ76B5Kzf8neqbVqvW/VlgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAxWKhAwB5WDFt0rg4SnYx1XbxWOMkN6WaEDoXMGyRrUrT9PlRUfzCmN3//IIt0kDoSCgnGgCU1p8O2n3s6A0bDnTXgSY/UKZpck2RtJekMYHjAa3ymLvuM7P7zdL7bP3A4o5He54PHQrFRwOA0li7f8fOqY043uRvknSEpAMl1QLHAoomlfsSRdHNMrt53LIVd5vkoUOheGgAUGjdB0yanqbpqTKdJNnrJUWhMwEl86hL36jFI75ZX/r8c6HDoDhoAFA4K2ZM6qwl6VzJTpd0QOg8QJtYb9JNSeSfmbhs9X2hwyA8GgAUgktR92snnOxm50r6K3GlD+TFTbrBoujvO5aueCh0GIRDA4Cg/nTQ7mNHDwy8W9IHJJ8aOg9QGabEpW8qSj424cE1q0LHQevRACCIZ2ZOHjO2b905Mn1C0qtC5wEq7Dm5fXz8Qyu+HToIWosGAC3lsxWvWTbxbDP7B0m7h84DYJBJN7oGzhm/bO3K0FnQGjQAaJnVr935eMV+ublmhM4CYKv+kJifMmnpqgdCB0H+aACQu9UHjp8YpfGlLp0jPnNA0a0z2Xnjlq34VuggyBcnY+RqzfSJZ8jsK5J2Dp0FQONcdtGEpSv+JXQO5IcGALlYOXPi+PhFfUWyOaGzABgac/vsuGUrLgydA/mgAUDm1hyw82GK/HpJXaGzABgec7t03LIVfxc6B7JHA4BMrTlo53e6+9dMGh06C4BsuPzvJjy46tLQOZAtGgBkwo9WrXvFpH9z2TmhswDIXJq6Zk9cuuLG0EGQHRoADNvz03etj4qS6yQ7KXQWAPlwqd8iHT3+/hW/Dp0F2aABwLD0zNht9zRKb3X5QaGzAMjdk2mUHDTxvtWrQwfB8PGFKxiy3pm7vCqJkp9T/IHK6Iw8/mroEMgGEwAMycqZE7viDfEiyfcOnQVAa7n7aRMeXLkgdA4MDw0AmrZy5sSueCD+quRvC50FQACuFTZi/f7jlnT/OXQUDB1LAGjKypkTu2oD0TclPyF0FgCBmHb2gZF/HzoGhocJABo2eOVvC11Rt8kPDp0HQFADUeQHd9y78rehg2BoaqEDoBxWzpzYFSe2UBY9a/IjQ+cBEFwtdfuMpLeHDoKhYQKAHdpU/N12NVOfS7uHzgSgGNzs0An3/vk3oXOgeUwAsF2DxT9eKGkfM93u0qzQmQAUh7m/T9K80DnQPCYA2KZNxd+0j8uWm3yKpBGhcwEolBfjmu1Vv/uFP4UOguZwFwC2avPiL8kjpf2i+AN4pVHJgL8ndAg0jwYAr7BF8Zdki112YNhUAArsrNAB0DyWAPAXVs6c2BX74Jr/xv/UbaY+dzb+Adi2KEoO7PjNqqWhc6BxTACwyVaKv0y6h+IPYEfSND41dAY0hwYAkrZe/F223CXu+QewQ8bzAEqHJQAMFn/9ZfGX5C49YBJP/APQCPf1G3ae8OCaVaGDoDFMACpuG8Vfki2m+ANogmlkfGjoEGgcDUCFbbv4q9vk00JkAlBeZtERoTOgcTwJsKJWzpzYFVtta8V/cOMfT/wD0DwmACVCA1BB2yv+Li2XRBcPYCimhg6AxtEAVMzKmRO74mjrxV+SS+oVT/wDMDRTXDIbPJeg4NgDUCE7KP6Si41/AIZjp95Dd+W5ISVBA1AROyz+g0/827eVmQC0n0RpZ+gMaAxLABWwcubErjjebvFn4x+ATERuY0JnQGOYALS5Roq/m5Y7G/8AZCCJolGhM6AxNABtrJHiL8nlbPwDkI3I05GhM6AxLAG0qZUzJ3bFtR0Wf0n6pUlHtSJTZbh9weX/FToG2ofJ3ijzD4fO0YhUTADKggagDa2cObkrrg00Uvy7TdqX+3Wy5fL/mvDrFxaEzoH2sfoNu8rK8tUt7kyWS4I3qs00Ufxl5ve4+KpfAKgiJgBtZOVRk7viZGChfMfFf/CJf3ZEWS4qSoW2GlmLVZ5H6/D5Lw3eqjbRTPEXT/wDgMqjAWgDTRZ/STzxDwCqjiWAkttU/KV9Ghznd5s0rSzTRAAbsVyHjDEBKLGNxX+RGtjw9xITG/8AAEwASmuz4r93o79n08Y/AEDl0QCU0Kbib40Xf0keufrcSrnxLzGzG919duggDWF9BXkoyxIAn//SYAmgZIZY/CXTYjcdlFOsPCWS5qZpyoN1ACBDTABKZOVRk7tqSbJIZs0Vf6nbvJQb/xKXzx2/+Pkruw/fY7aX5NIioq9GxmLF4vOPrNEAlMTKoyZ31TxZpKjJK39Jct3jVrqv+k3cB4u/JB6Egmrj848c8FaVwKbi38SGv5e4tFxWuq/6/cviDwDIHA1AwQ2n+EtyK98T/yj+ANACLAEU2MqjJnfVlDS/4e9liyUdmWWmnCVuPnf8Hdso/mXZBQ3kgc8/MsYEoKA2Ff+hXflLG5/4l2GkvG2/+AMAMkUDUEAZFH9JKtMT/yj+ANBiLAEUzMqjJnfVbHjF36XlptJs/Bu81a+R4l+WEWhZdmujXPj8I2NMAAoki+Kvcm38a7z4AwAyRQNQEBkVf2lw418ZvuqX4g8AAbEEUAArj5rcVYvSRVLTT/jbUreZpnnxR3CJu80df8ezjRf/WIOzjTKgrUbW+PwjB7xVgb1c/Id95S9J97gXfuNf88UfAJA5GoCAsiz+g1/1W/iNfxR/ACgIlgACWXnU5K5anNmVv5usV/Iib/xL3Gzu+EXDKP4lmYACueDzj4wxAQgg4+IvuS+WvMgb/4Zf/AEAmaIBaLHMi7/UbWZFfuIfxR8ACoglgBZaefzkrtpApsVfGnziX1G/6jdxZVj8yzICLf5dGCgjPv/IGBOAFsmj+Bd841+2xR8AkCkagBbI6cp/48a/Qj7xj+IPAAXHEkDOVh4/uauW+CLZsB/ys6WNX/VbuLlg4q7si3+pHoTCDBQZ4/OPHDAByNGm4p/tlb/khf2q33yKPwAgczQAOcmt+EuSFfKrfin+AFAiLAHk4OWxf/bF32Ubv+q3UGO2xE1zx/885+JfkgkokAs+/8gYDUDG8iz+ktzkRdv415riDwDIFEsAGcq5+EvF+6pfij8AlBQTgIysOnbvKbGvu12RpuT0Emsl7ZvTzx6KxN3mjP/5M9e07BXLMgIt1OoM2gaff2SMCUAG+o7d89WxrbtNrsdyexHXvZJ2y+3nNydxae7421pY/AEAmaIBGKbuE/fYdcCSWyXtI9MsuW7P+jXcbbnMivLEv8Hiz9gfAEqNJYBheOZtk8d4v98s0wGb/qNplsl+5vLjM3oZjyztc1kRNv4lbjZn/E8DXPnHKs9okbYaWePzjxzQAAyRz1fUfYeulNnrX/H/pOMl3S5ZFl/Ss9hlR2bwc4YrcfO5QYq/JM6AqDY+/8ge79QQdd85+bMynbLtX2GzTPrZsF7E1W1mRdj4l7hpzvifMvYHgHbBBGAI1v7V5LfL9ZEd/brBSYAPfRJgPvhVv2F3/yYunzv+p8+G3/BXll3QQB74/CNjTACa1H3cHgfI9R01/M/RZpkNZRJgyxV+9J+4uPIHgHbEBKAJfuK0Ud1J3zWS6k39Pul4WVOTANfgE/9Cvj+Je0Gu/F9SliugsizVolz4/CNjTACa0J32fkbSQUP73TZrcDmgIaGf+PdS8efKHwDaFA1Ag7rfsscsuX1oeD+loeWAblPQjX+JO2N/AGh3LAE0wE+cNqo77fuaMmiYNm0MtG0sB5jf464sbh8cisFb/W4p0Nj/JdwFhSrj848c8FY1oDvtv0TS/pn9QLNZ8lcuB7hsuTwK9cS/l4o/V/4AUAE0ADuw9qRXv0byj2X+g+0VzwnwyLxP8hBP/Bu8z5/iDwCVwRLAjqT6P7J8HsP78hMDNUvSYpeODLDTN3HZ3PG3PFW8sf+WrCzboIEc8PlHxpgAbEf3W199jKS35fwyszTYBITY+Je4fM74W57iyh8AKoYJwHa46TMteqkQm/42Xvk/XfwrfwBA5mgAtmHNiXueKPkbQ+fISeJuc0t35V+WCWhZdmujXPj8I2M0ANtg8r8PnSEnibvP4cofAKqNPQBb0X1S55slHRY6Rw42XvmH+kpfAEBRMAHYCpdfUJpxW+MSN5s7/sclG/u/hAehoMr4/CMHNABbWHXCHntJnvfO/1Yb3O3/Y8b+AIBB9GpbiOL4XRrst9vF4JX/zYz9AQAvYwKwGZ+vqOdu+9/ePuP/xKXyjv23VJoHoZRlVotS4fOPjNEAbGbNks7jI3lX6BwZSdxtzvibn+TKHwDwCiwBbCZK/bTQGTIyeOVP8QcAbAMTgI38aNW6TSeHzpGBxL2Nxv6bYwKKKuPzj4zRAGzUW3/1LEm7hs4xTImbzRn/I678AQDbRwOwUep2Qmk67G171qRT1r6t85TQQbLm7nuGztA4S0InAIAdoQF4SaS3ho6QgT0lnx06RC5K1JwlUdQdOgPaDA8CQg54qyT1nLTXHpJmhM6B9hClSU/oDACwIzQAkrw2cIRKdY2JIjNnAgCg+FgCkOSmw0NnQPuIa8ma0BnQhrhEQcZoACTJrR2/+Q9hrBv9umee1k2hY6C9sAkA2av8O+WDffWBoXOgTZiW23yloWMAwI5UfgKw6m2TO2umCaFzoE2YHgkdAW2qLEsAZRlUgAlAHEfTQ2dAW3k4dAAAaETlGwClmho6AtqI2eLQEQCgEZVfArDYpjCyQkaSxKM7Q4dAG2IPIHJQ+bfKXe3y9b8I796J339sdegQANCIyjcAJu0WOgPahNvC0BEAoFGVXwKQlf4bAFEQHvmC0BnQxspyFwBKo/ITAEmTQgdAW3hk/I1P3h06BAA0igmAbGzoBCg/k64KnQHtjhEAskUDYBoROgJKL01SpwFAvspS/8tytwJYApA0KnQAlJ3fNOH7Tz4aOgUANIMGgL8DDJdHnw8dAQCaxRJAWcZqKCSXfjb+xsfvCp0DbY4HASEHvFXAMETu/xQ6AwAMBQ0AMETudm3HjU/+InQOVEBamuv/cmWtOJYAWALA0HSPiJKPhg6Bakhj6zcvR11NzXpDZ0BjmAAAQ2H2T2MWPPV06BiohihJu0NnaJSZlyZr1dEAAM37dcfEXb4YOgSqY2Bk/EToDI2qxQOPh86AxrAEYKwBoCkrBxTPtiuWbAgdBNUxYf/HnuheNqVf0ujQWbbHpL7R1z7zVOgcaAwTAKBxLunsSQv+UJqrMbQHm69U0pLQOXbEpbutPDcsVh4NANAos8+PW/D490LHQDW5q/BfN23uhc+Il7EEwAoAGmDSNfUDHvu70DlQXW5+k5l9KnSO7bEo/n7oDGgcEwBgB9z183r3iHkbx7BAEBMWPLFE0tLQObbJtax+3R/vDx0DjWMCwAQA2/fLF73v7faTF14MHQQws6+6/Guhc2ydfyl0AjSHCQCwLW4/6EiTt+y24IWe0FEASaqvrX1TUuGeP2HSEx3e8a3QOdAcGgBga8y/1fH8Y//TFjzVHzoK8BL7yfIX3f3C0DlewezjtmDZ+tAx0JzKD8DXnj6FW1awuQGZXdJxzWOXcjsTisglW3v6lJ+adFzoLJJk8ls7rn3iraFzoHnsAaAHwib+lBSdOe6aP94ROgmwLSZ5j0Vnpe73SdojcJznI6XzAmfAELEEAEiS64caOXDIuGsp/ii++jV/fM5Mp0taFzDGOslOHXvtk88EzIBhqPzl79oz9mLMW2FmekKpfaTj2j/eEDoL0KzuM6e8w13XSdbiaa4PyHXauGt5MFaZMQFAVW0w05fX7TRqBsUfZdVx9eM3KopPMVNfq17TTH3uejvFv/yYADABqJpek/5v7PFlY6599MnQYYAsrD6za2bk0fWS9sn1hdyXp67/NeG6x+/J9XXQEjQAZ9IAVMRzLr/CfNSXx13zyJ9DhwGytnL2PuNrtfQLMs1T9uf2VPL/2GAjPrLzVcvXZvyzEQgNAA1AO+uV+fdcunrc03v/1BYtGggdCMjb2jOmHC6zf5Z0TBY/z2U/V+oXj7/2sV9l8fNQHDQANADtJDHZfe5apMgW9UW9C/f4znO9oUMBIaw5a683WqpzZDpV0rhmf7tkN3jq36Dwty8agLNoAEqkV1KPpF6TrXLzZyR/2NLo94r8kYGa7pv4zcdWhw4JFInP3WunnvV+eCodY2YzJO2nwecH1Df+kh5Jz0p6xKUHI9PC+oraXfaT5Xz/RZujAShLA2BaMO7Kx04LHQMA0B54EiA9EACggmgAqP8AgAriQUAAAFQQDQAAABXEEgBLAACACmICAABABdEAAABQQSwBlGUJoCw5AQClwAQAAIAKogEAAKCCKr8EYFaW2XpZcgIAyoAJAAAAFUQDAABABVV+CYDJOgCgipgAAABQQTQAAABUEEsAZVkCKEtOAEApMAEAAKCCaAAAAKgglgBK8yAgAACywwQAAIAKogEAAKCCWAJgBQAAUEFMAAAAqCAaAAAAKoglgLIsAZQlJ4Bh8/Onjep+MT3U0uhgSdMkf5XJx7gslavf5c9YpN+nHt03bs89f2PzFw2EzozyoQEAgALwC/Yc3dsz8h2SndHT78eabLTkL///l64CTDKZ5FIkV+9TT/R2nz31Vsmurq8Z9QNbsGx9oD8CSoYGAAACWnHWtHEjR6cX9HTb+yTt2uzvd9lYSadIfkrP+HXPrD176hc7ov5/tSue6cs+LdoJewCsJAeAttNzzrQ5I0f7wzKbL9OuGZwrJpvpc90++rdrz5l6Suv/RCgTJgBUVwAttuL8aeNGrrOvu/z0PJ5GatIUSTeuPWfad9aNGPXe3f5tWU/mL4LSYwIAAC20+uz99h65Tr+R/PS8X8ukOaM3vHhn73te+6q8XwvlQwMQerTPMgBQGd1n7/vaOBr4pUz7tvDccbBrwy9Xv2fa1Fb9OVEONAAA0AJ9573m1R75TyRr+dW4S3vH0qI17546rdWvjeKiAQCAnPncvXZK0vRHG9fmQ9kziu02JgF4CQ1A6LF+owfvFFBaPSNrn5fpkODnEVNnbFpIEwCJsgIAuVp7ztQjZHpf6Byb6YxNi9a8l+WAqqMBAICc+HxFFtlXVbxtvHtGCcsBVUcDEH4k19gBoHS6n532NpleF/z8sa3lgIjlgCqjAQCAnJjpw6Ez7ABNQIXRAJiV5OCtAsqk/317T5HZm8KfO3Z4dMax0QRUEFUFAHKwIYnPUHkW8AabgL99zT6hg6B1aAAAIAcW2bGhMzSpM5YvYhJQHTQA4TfiNHbwTgGl4fMVSTo8+Hmj+aMzrjEJqArKCgBkbN0Le3dKqofOMUSdsfmi1eczCWh3NAAAkLEBj8p+Bd0Zp3Ybk4D2RgMQfuTW2AGgNNziCcHPGcM/53TFEZOAdkYDAAAZizwdEzpDRpgEtDEaAADImEsvhs6QISYBbYoGIPxDOBo8Qv9FAWiUxVob/pyR6dEZe8wkoM3QAABAxtIofjx0hux5VxyLSUAboQEAgIx19Nf/IGlD6Bw5YBLQRmgAQu+0bfTgnQJKw65YskGmJcHPG7kc3hXXmAS0A8oKAOTATItCZ8hRZ6z4ttUXMAkoMxoAAMiBpfbd0Bny5V3xAJOAMqMBCD5Oa/AAUCpjv/rwb2R6OPi5I9+jMzYmAWVFAwAAufEvhk6QPyYBZUUDAAA5qcf935L0TOgcuWMSUEo0AOFHaCwDAG3KLn+q38w+Efzc0ZLDu+KUSUCZ0ACE/1fTxAGgbMZ+6eGr5NHPwp8/WnJ0xlF82+r377d3Zn+ByA0NAADkyCQ3q/2NpD+FztIiXXGs25kEFB8NQPCGucGDdwoorfqXlj7n8tky9Qc/l7Tm6IxjJgFFR1kBgBYY96VH7nTTGZIGQmdpkcEnBtIEFBYNAAC0yLjLH75JbqerPb8nYGu64hrLAUVFAxB+VNbYAaAtdHzpd99VZGfItCH4eaVVywG1eOHqj9EEFA0NAAC0WMcXfvddmZ2h6kwCOuMBmoCioQEAgABoAhAaDUD48RjLAEBFbWoCqrQckNAEFAUNAAAE1PGF331XqtgkgCagEGgACtASN3bwVgHtanASoDMl2xD+XNOSgyagAKgqwf8dNHjwTgFtreOyh2+Q+ZmqzHKAdcYpTUBIlBUAKIiOyx6+QfIzVZnlAJqAkGgAAKBAaALQKjQAwcdgDR4AKmNTE1Cl5QCnCWg1GgAAKKCOyx6+QV6xSQBNQEvRAABAQdEEIE80AMFHX00cACqn47KHb1BUseUAxQtXX/iafTL7S8RW0QAAQMF1fG7jLYJVmgQkEU1AzmgAAKAEqtcEqIsmIF80AGblOHingMobbALiM2U2EPyc1JqjK05ZDsgLZQUASqTjc8tukKIzJA2EztIiNAE5oQEAgJKhCUAWaACC7HIdwgEAm9nUBJgGgp+fWnN0xU4TkCUaAAAoqY7PLbtBXrFJAE1AZmgAAKDEaAIwVLXQAYJjvI5h6P34fpOTOHqDpNeYa4pLY00aEzoXqiaVpGcldQYO0ipdNcU/X3Xh/sdMvPR3j4UOU1Y0AECTui967QxLNMdNf51K+5m//P/oJ4HWcGmvEbKFNAFDRwMANKjnogOO80QXK/VjnEoPBEcTMDw0AFaSM3lJYrajvo8ftGcSD1zurlMHd83wZgBF4dJeNdntqy888JgJlz74h9B5yoRNgMB29Fx0wN8k8cBDkk4NnQXANnXFlixcfeGBbAxsAhMALuawFT5fUc/66V9w+Qf5jACl0FWzhI2BTWACAGzBZyvuefGAb0v+wdBZADTOpb1GRNHC/k9M7wqdpQxoAIAt9Ox7wOUynRU6B4DmubTXQOw/655/0G6hsxQdSwCMd7GZnk9Ov8Ddzw+dA8Cw7KsNG67z2TreFigJHaaomAAAG/V+avqh7n5p6BwAsmBH9+x7wCdDpygyGgBAg+v+aepXSBoZOguAjJg+2fOp/Q8MHaOoWAIoyxJAWXKWVM/+0/9W7oeEzgEgUzVPo8slHR86SBExAUDl+XtmjpD7x0LnAJAD03FrL55+VOgYRcQEoDSX1mXJWT69u647UzJuGwLalJk+JunO0DmKhgaAulp5Hmlu6AwAcnVSz0Uzdq9/ZulzoYMUCUsAqLSe+dP3kPTm0DkA5KrmsU4JHaJoaABQbYmOFf8OgArw40InKBqWAFgCqDSPdKQ8dAoALcBGwC1w5YNqS3VA6AgAWmKPNfOnTwodokhoAFBtJr4+FKiIWqKpoTMUCUsAZVkCKEvOsjFNCB0BQGu4jH/vm2ECgGozjQ0dAUBrpFI9dIYioQFAtbleDB0BQGvESteFzlAkLAEYs/VKM+uWNCZ0DAD5S0zdoTMUCRMAVJpLT4bOAKA1ajV7PHSGIqEBQKWZ9HDoDABaom/0wNKnQ4coEpYAWAGoNDPd7dJZoXMAyJnp13aJ0tAxioQJAKrN7LbQEQC0gGtR6AhFQwOASqtf8uCDkj8SOgeAnHn03dARioYlgLIsAZQlZxlFdrVc80PHAJAT09KOTz2wNHSMomECgMqzxL8uqT90DgD5cNfloTMUEQ0AKq8+f9mf5Ppm6BwAcvFER+pXhg5RRJVfArCSPAioHCnLy2r6B6V2uqSJobMAyI67f8zmL1sfOkcRMQEAJNUvXvqcuV8UOgeATN3accnS60OHKCoaAGCjsZcs/ZrJbgydA0AmnrdoYG7oEEVW+SUAZuvY3PokeveIWvIaSTNCZwEwZOvSyE4dd9FDz4YOUmRMAIDNTJx/3+pI0QmS/hg6C4AhSdz9rHEXPXBH6CBFRwMAbGHMJ+9/2mzgSMnuC50FQFMSmc/t+NRSlvIaQANgJTl4p1pq7MUPPbu+NuJoM/9u8Peeg4OjkSORbE794qXc8tcgygqwDZMuXLJm7MVLTzXpXEmrQucBsE2J3ObUP/nANaGDlAkNALADYy9+8ArfYPub9K+S1oXOA+AvUPyHiLsALHQAlEHH/Aeel/T+3n9+7T/LaudImuPStNC5gIpLZDan/ncU/6GgAShNB1CWnO1t7MUPPSvpHyX9Y/elB09XomPN/FBJ+0nqMqnuUj1sSqASErm/s34RxX+oaACAIeq48P5lkpaFzgH0Xzq9ayCNF5q0T+gsLZLIbW794geuDh2kzGgAuLAGUGL9l07vGvB4oVmFir/Z3PqF97Pbf5jYBAgAJbWp+Ffpyp/inxkaAAAoIYo/hoslgLIsAZQlJ4Dc9V86vWtAFRv7i+KfNRoAACiRvk/P6BxQVK0rf4p/LlgCAICS6Pv0jE6vUfyRDSYAjNYBlEDfZTM6fSBa6NLU0FlaZPBWP4p/bpgAAEDBUfyRByYAjAAAFNhg8a8tdHl1ir80j+KfPxoA6j+Aguq7bEanJ7WFbhUq/q559U/c/53QQaqAJQAAKKBNxb9KV/4U/5aiAQCAgqH4oxVYAijLEkBZcgIYlr7LZnR6WrGxv2le/aMU/1ZjAgAABbGp+Ffpyp/iHwwTAK6sARRA32UzOt0rduUvin9ITAAAILBNxb9KV/4U/+BoAAAgIIo/QmEJwFgDABBG32UzOl21hW6aWpH1yERu8+ofvZfiXwBMAAAggE3Fv1qP96X4FwgNAAC0GMUfRcASQFmmbmXJCWC7+i6b0elRbaF7hYq/2bz6BRT/oqEBAIAW6fvyQXt4TQshAAAMnklEQVQmA9Eic+0TOkuLJHKfW//wfXyxTwHRAABAC6y6/JAJ6YB+bKpQ8TebR/EvLhoARusAcubXz457n/7992U6KHSWFklkPrf+IYp/kbEJEABy1vPUI5dImhU6R4skks2rf+h+in/B0QAAQI66v3DwdDO7KHSOFhks/mz4KwWWAFgCAJAji+zfVI1zbSIx9i+TKnwod6AsHUBZcgJ4Sc/lrzte0ptD52iBwW/1+yDFv0xYAgCAvJg+EjpCCySSza1/kLF/2TABKMuFdVlyApAk9X7ldZM91VtC58hZIte76h+6hyv/EmICAAA58NRnS4pD58hRIre59Q/d++3QQTA0NAAAkI/jQwfIEVf+bYAGwEpyACgNd5nMjgp+3sjnSBRx5d8OaAAAIGP9lx88WdKE0DlykEh6V/18rvzbAQ0AAGQsiaJ2/Ka/RK559Q9w5d8uuAuA8TqAjEWxT/L2OrkMrvlzq19boQEAgIy5NCZ0hgwNPuTnfIp/u6EBaK8uHUABuOINJg8dIwuJ3N9F8W9PNABlqf9lyQlAFnl3G9T/RHKu/NsYmwABIGPuyZOhMwxTIvN31d9P8W9nNAAAkLH62ImPavCWuTIavPJ/H7v92x0NQPiHavAgIKDN2LxF62R6IPh5YygP+eHKvzJoAAAgD6bbQ0doUiLnyr9KaAAAIAee+vdCZ2hCInHlXzU0AOFHbiwDAG2o/ud775TpieDnjUbG/hFX/lVEAwAAObD5SuX2ldA5dmDwPv+/5cq/imgAACAnLya1KyRfGTrHNgwWf678K4sGwKwcR8QaAFA2O3/gV2tddknw88crj1Syd1P8q40GAAByVN9l6tckvzt0js0kMptXf++Sb4UOgrBoAAAgR3bagmQgsjMkrQmdRVIq17vr5/2GK3/QABRgB25jB4DSmnDukkfNfI5MA0F3+3Plj83QAABAC4w9754fmuw8KcjXBCWSvYsrf2yOBgAAWmTseb/5d8nfKWlDC1/2RTedQfHHlmgAQo/2WQYAKqV+3j1XeuwnyPSnFpw3Ho9MszrOXbKgdX9ClAUNAAC0WMc599ymqHaIS9/P6SVcrqsGkvWvG3Pukl/l9BoouVroAABQRfVzfvWcpFN6vvbfTpDZv0g6JIuf67K7PEo/Me6ce+7I4uehfdEAWElm62XJCaAp9fPuuUXSLT1X/Le3uuxck50oaacmf0yvpB94al/rOO/uX2SfEu2IBgAACqD+nnv+U9J/rvz6zPGjIjvaUx0ts4MknyZpD0kjN/7SFyV/VrLfy3WfyW8fM3rDInvnA73h0qOMaAAAoEAmnbtkjaSbNh6b+NdnjtCzHW7zFw2ESYZ2QwPAZB1ACdi5S1p56yAqgLsAAACoIBoAAAAqiCUAlgAAABXEBAAAgApiAlCWCUBZcgIASoEJAAAAFcQEgEtrAEAF0QBQ/wEAFcQSAAAAFUQDAABABbEEwBIAAKCCmAAAAFBBNAAAAFQQSwBlWQIoS04AQCkwAQAAoIJoAAAAqCCWAIzZOgCgepgAAABQQTQAAABUEEsArAAAACqICQAAABVEAwAAQAWxBFCWJYCy5AQAlAITAAAAKogJAAC0OZ+vqHfqGw6U+YGuaD95upu51SXJzXuk6DlT+rDS6MGxf/zVUpuvNHRm5I8GoDQPAipLTgBF4AuPrvU91fdWl/1Nr+ktknaWbPBMYtGmU4ptOrdEUiz1Tjvszz1X2q1mftWYyaNvtWMWDYT5EyBvNAAA0Eb8+sNH96z3s3ufXvdRmXUN4UfsIvmZ7jqz9+n+x7uvPOzz9Q2j/93mLVqXeVgExR4AAGgTPVceelzv+vRek39Z8qEU/y1NMemrPSP6l/VeddhJGfw8FAgTACbrAErO/9/RO/WO7P+spA/k8fNN2selH/dcddh3xvYMnGfnLunL43XQWkwAAKDEeq4/dI/ekX2LlVPx38Kc3nrtFz1XH7Z7C14LOaMBAICS6r/qiCm2we6U7HUtfNmZ5v7L/m/PzGKJAQHRAFhJDt4pAJtZe/XMXRJLbnGzqa0+H7nZ1HRE7efd3z5itxb9cZEDygoAlIwvPLoWqXajpP2DZXBNs1pynV8/Ow6VAcNDAwAAJdPzbN98SW8KnUPS0T0DT1wSOgSGhgYg9Gi/0QMAJHVf+/oZZvbx4OekjYeZLuq5+rCDcv+DI3OVvw3w5adgAUDxWRr/q5mNCJ1jMzUzu1zScaGDoDlMAACgJLqveePRZvbm0Dm25PJj+695QxGWJNCEyk8AGAAAKIsoso/KPXSMrUoVfUzSHaFzoHFMAACgBHquPmx3ub81dI7tOJEHBJULDQAAlEAURbNV7KltzSJ7R+gQaBwNQAF20TZ08E4BleaWHhf8PLTDw47N728AWaOsAEAp2JGhE+yYsxGwRGgAAKDg1l49cxdJu4bO0YDd11x/+KTQIdCYIq8ntQZ3AQAouNrIEVM9DZ2iMbXUpkpaGToHdowJAAAUXJrYhNAZGuVRUpqsVccEQOYqxRzAO/sWHD47dAoAQbzBvQSnKUmRrB46AxpDA2DaIGlk6Bg7Zm906frQKQAEUo76L5evC50Bjan8EoBJL4bOAADtIlLcEzoDGlP5BsCl9aEzAEC7SNy7Q2dAY1gCMPVK2jl0DABoBzV3JgAlUfkJgKSnQgcAgDaRjpKeDh0Cjal8A2DSY6EzAECbeNJOu6s/dAg0pvJLAG72mFTMr9cEgHKxR0InQOMqPwGQ+6OhIwBAW3CnASgRJgA13W1pSW6wBYACc9OS0BnQuMpPAMbed9cySWtC5wCAsotrtUWhM6BxlW8AbL5Smd0dOgcAlJrpidEn/+KPoWOgcZVfApAkue6Q6fjQMQCgvHxh6ARoTuUnAJLkUfq90BkAoMzM7EehM6A5NACS6m+/60Ez/S50DgAoqbWj1/uPQ4dAc1gC2MilG2W6KHQOACgd8wU8AKh8mABslKa6RjwRCACalppdHToDmkcDsFHHOxYvNem20DkAoGQeqt+zeFHoEGgeSwCbcUVfkqXHhc4BAGXhpn+x+UpD50DzeATeZtxl/T848iGX9gudBQBK4Mkxf1o31c5dsiF0EDSPJYDNmMlTt8+EzgEApWB2KcW/vJgAbMFd1vfDI38t6fWhswBAgf12zLPrDqEBKC8mAFswk0eKPho6BwAUWSo/n+JfbjQAWzH65Dtul3Rj6BwAUEQuXddx8mLumio57gLYBveB91pUO0rSbqGzAECBrIiUfiR0CAwfE4BtqP/1r56T6ZzQOQCgQFzu7x7ztrueDh0Ew0cDsB1j/8cvfyD5f4TOAQBF4KYvjj158U2hcyAbLAHswJh+f3/fWDtQrkNDZwGAcOzXY/tWXRg6BbLDBGAH7LS7+l0jTpb0ROgsABDIo55sONlOW7Y+dBBkh+cANKj7B0dOjyJbLGlc6CwA0EIvxKajdvrvdz4SOgiyRQPQhP6b3zQrTf1HMtVDZwGAFlgri44ee9Iv7g0dBNljCaAJo0+643aZHyNpZegsAJCz55TaMRT/9sUEYAh6f3LEoUqjWyRNCp0FADLntjyOkhN2Omnxo6GjID80AEO07pbDpyVp/D1JM0JnAYDMuH7tAxtOrv/1r54LHQX5YglgiHY64a7lY0bXDpe0IHQWAMiAu+vLY3pXvYniXw1MAIbJXdZ/81EXuOnTkkaHzgMAzbMVks8be9KdPwydBK1DA5CRdbe+ed+BJP2GSbNCZwGARrnZddGGgY/weN/qoQHIkLus75Yj3yPZpyXtEjoPAGzHb1OPzu846Rd8q19F0QDk4IWbjuwYMyK6QKYPSxofOg8AbOYxyT8/Ztf+b9jrl2wIHQbh0ADkaM0th0+qacSHpfRsyXYPnQdApf3W5Z8du0v/NRR+SDQALeHXTx/ZP37Sye7+HsmOE3dfAGiNNZJ9N5VdWf+v22+3+UpDB0Jx0AC0WN/NR+/p8cBJcjtJ0vGSxobOBKCtPCHXQov0o9Ej4x/ZMYvWhQ6EYqIBCMhvPnHUurj3MDe9zuUHK9UhMh0gaVTobAAKz2V6Qq7fS/aIlC6JYy3a6fg7/xA6GMqBBqCAVi08ekK8bsPuI2q2q7t2lVQLnQlAWO7eEynuTZX2xrFWjYprz3B1DwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAO/n/zQ22mk1xcx4AAAAASUVORK5CYII="
)

# Module-level UI instance
_ui_instance = None


class ExportCancelled(BaseException):
    """Raised at a progress checkpoint once the artist clicks Cancel.

    A BaseException, not an Exception, so the many per-format
    ``except Exception`` handlers let it through on its way out to
    _on_export instead of logging it as one more failed format.
    """


class _ExportInputBlocker(QObject):
    """Application event filter installed for the length of an export.

    The export pumps the Qt event loop so the Cancel button can be
    clicked, but anything the artist did to the scene in that time
    would be thrown away by the snapshot restore. So every mouse, key
    and wheel event aimed at a widget is swallowed, except those for
    the Cancel button and for a modal dialog the export itself opened
    (the sky dome question, for one). Closing a top-level window (Maya
    itself) is refused too.

    Events addressed to the top-level QWindow are let through: Qt
    re-sends them to the target widget, where they are filtered.
    """

    _BLOCKED = (
        QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
        QEvent.MouseButtonDblClick, QEvent.Wheel,
        QEvent.KeyPress, QEvent.KeyRelease,
        QEvent.Shortcut, QEvent.ShortcutOverride,
        QEvent.ContextMenu,
    )

    def __init__(self, cancel_button):
        super(_ExportInputBlocker, self).__init__()
        self._cancel_button = cancel_button

    def eventFilter(self, obj, event):
        if (event.type() == QEvent.Close
                and isinstance(obj, QWidget)
                and obj.windowType() == Qt.Window
                and QApplication.activeModalWidget() is None):
            # Closing Maya mid-export would offer to save the
            # half-exported scene over the artist's file before the
            # snapshot restore runs. Refuse; Cancel first.
            event.ignore()
            return True
        if (event.type() not in self._BLOCKED
                or not isinstance(obj, QWidget)
                or QApplication.activeModalWidget() is not None):
            return False
        return obj is not self._cancel_button


# ---------------------------------------------------------------------------
# VersionParser
# ---------------------------------------------------------------------------
class VersionParser(object):
    """Parse version from Maya scene filename using _v## pattern."""

    VERSION_PATTERN = re.compile(r"_v(\d{2,3})(?=\.|$)")
    # Maya auto-increment suffix, e.g. ".001" in "shot_v01.001.ma"
    INCREMENT_PATTERN = re.compile(r"\.\d{3,}(?=\.\w+$)")

    @classmethod
    def _strip_increment(cls, scene_name):
        """Remove Maya's auto-increment suffix (.001) from a filename."""
        return cls.INCREMENT_PATTERN.sub("", scene_name)

    @staticmethod
    def parse(scene_name):
        """Extract version from a scene filename.

        Ignores Maya's auto-increment suffix (e.g. "shot_v01.001.ma" -> v01).

        Returns:
            tuple: (version_str, version_int) e.g. ("v01", 1)
                   or (None, None) if no version found.
        """
        clean = VersionParser._strip_increment(scene_name)
        matches = VersionParser.VERSION_PATTERN.findall(clean)
        if matches:
            digits = matches[-1]  # Use the last match
            ver_int = int(digits)
            return ("v{:02d}".format(ver_int), ver_int)
        return (None, None)

    @staticmethod
    def get_scene_base_name(scene_name):
        """Return scene name stripped of version, task name, increment suffix,
        and extension.

        The last underscore segment before the version is treated as the
        task name and removed.

        e.g. "shotNum_plateNum_taskName_v002.ma" -> "shotNum_plateNum"
             "shot_task_v01.001.ma" -> "shot"
             "shot_v01.ma" -> "shot"
        """
        clean = VersionParser._strip_increment(scene_name)
        name_no_ext = os.path.splitext(clean)[0]
        # Remove the last _v## occurrence
        parts = VersionParser.VERSION_PATTERN.findall(name_no_ext)
        if parts:
            last_ver = "_v" + parts[-1]
            idx = name_no_ext.rfind(last_ver)
            if idx >= 0:
                base = name_no_ext[:idx]
                # Drop the last underscore segment (task name)
                if "_" in base:
                    base = base.rsplit("_", 1)[0]
                return base
        return name_no_ext

    @staticmethod
    def parse_folder_name(folder_name):
        """Parse an export folder name into base and version.

        The folder name follows the pattern:
            {shot}_{plate}_{tag}_{version}
        e.g. "SHOT001_pl01_track_v03"
             -> base="SHOT001_pl01", version="v03"

        The base is everything before the tag, the version is the
        trailing _v## segment, and the tag (between base and version)
        is discarded  -- callers supply their own per-format tag.

        Returns:
            tuple: (base, version_str) e.g. ("SHOT001_pl01", "v03").
                   Falls back to (folder_name, "v01") if no version found.
        """
        matches = VersionParser.VERSION_PATTERN.findall(folder_name)
        if matches:
            ver_digits = matches[-1]
            version_str = "v{:02d}".format(int(ver_digits))
            last_ver = "_v" + ver_digits
            idx = folder_name.rfind(last_ver)
            before_ver = folder_name[:idx]
            # Drop the tag segment (last underscore-separated part
            # before the version)
            if "_" in before_ver:
                base = before_ver.rsplit("_", 1)[0]
            else:
                base = before_ver
            return (base, version_str)
        return (folder_name, "v01")


# ---------------------------------------------------------------------------
# FolderManager
# ---------------------------------------------------------------------------
class FolderManager(object):
    """Create and manage export folder structure."""

    @staticmethod
    def build_export_paths(export_root, scene_base_name, version_str,
                           tag="track", qc_tag=None,
                           folder_name=None):
        """Build the full set of export paths.

        Args:
            scene_base_name: Base name portion (e.g. "SHOT001_pl01").
            version_str: Version string e.g. "v01".
            tag: Naming tag for export files (ma, fbx, abc).
                 "cam" for Camera Track, "charMM" for Matchmove,
                 "KTHead" for Face Track.
            qc_tag: Naming tag for QC playblast files (mov, png, mp4).
                    Defaults to *tag*, so each product's movie carries
                    its own name (cam / charMM / KTHead).
            folder_name: Full export folder name. When provided, used
                as the subdirectory under export_root instead of
                scene_base_name.

        Returns:
            dict: {"ma": path, "fbx": path, "abc": path, "mov": path, ...}
        """
        paths = {}
        dir_name = folder_name if folder_name else scene_base_name
        dir_path = os.path.join(export_root, dir_name)
        for fmt, ext in [("ma", ".ma"), ("fbx", ".fbx"), ("abc", ".abc"),
                         ("usd", ".usd"), ("nk", ".nk")]:
            file_name = "{base}_{tag}_{ver}{ext}".format(
                base=scene_base_name, tag=tag, ver=version_str, ext=ext
            )
            paths[fmt] = os.path.join(dir_path, file_name)
        # QC playblast -- named after the product it reviews
        qc_tag = qc_tag or tag
        qc_base = "{base}_{tag}_{ver}".format(
            base=scene_base_name, tag=qc_tag, ver=version_str
        )
        paths["mov"] = os.path.join(dir_path, qc_base + ".mov")
        # PNG sequence: subfolder with same base name
        png_dir = os.path.join(dir_path, qc_base)
        paths["png_dir"] = png_dir
        paths["png_file"] = os.path.join(png_dir, qc_base)
        # MP4 (ffmpeg) output and temp directory
        paths["mp4"] = os.path.join(dir_path, qc_base + ".mp4")
        mp4_tmp_dir = os.path.join(dir_path, "_tmp_mp4")
        paths["mp4_tmp_dir"] = mp4_tmp_dir
        paths["mp4_tmp_file"] = os.path.join(mp4_tmp_dir, qc_base)
        # Witness-camera "qc" MP4 (all three tabs) -- a second,
        # HUD-less render from a locked-off side camera, sitting beside
        # the main .mp4.
        witness_base = qc_base + "_qc"
        paths["mp4_witness"] = os.path.join(
            dir_path, witness_base + ".mp4")
        witness_tmp_dir = os.path.join(dir_path, "_tmp_qc")
        paths["mp4_witness_tmp_dir"] = witness_tmp_dir
        paths["mp4_witness_tmp_file"] = os.path.join(
            witness_tmp_dir, witness_base)
        # Array Cam MP4 (Camera Track) -- the tracked camera's view with a
        # world-locked bipyramid grid in front of it.
        array_base = qc_base + "_array"
        paths["mp4_array"] = os.path.join(dir_path, array_base + ".mp4")
        paths["mp4_array_tmp_file"] = os.path.join(
            dir_path, "_tmp_array", array_base)
        # Composite temp dirs for multi-pass MM/FT playblasts
        composite_tmp = os.path.join(dir_path, "_tmp_composite")
        paths["composite_tmp"] = composite_tmp
        paths["composite_plate"] = os.path.join(
            composite_tmp, "plate", qc_base)
        paths["composite_color"] = os.path.join(
            composite_tmp, "color", qc_base)
        paths["composite_matte"] = os.path.join(
            composite_tmp, "matte", qc_base)
        paths["composite_crown"] = os.path.join(
            composite_tmp, "crown", qc_base)
        return paths

    @staticmethod
    def ensure_directories(paths):
        """Create all necessary directories for the given paths."""
        for fmt, file_path in paths.items():
            dir_path = os.path.dirname(file_path)
            if not os.path.exists(dir_path):
                os.makedirs(dir_path)

    @staticmethod
    def build_ae_export_paths(export_root, scene_base_name, version_str,
                              geo_names, folder_name=None):
        """Build export paths for AE JSX + OBJ files.

        Args:
            export_root: Base export directory.
            scene_base_name: Base name portion (e.g. "SHOT001_pl01").
            version_str: Version string e.g. "v01".
            geo_names: List of geometry child names for OBJ files.
            folder_name: Full export folder name (used as parent dir).

        Returns:
            dict: {"jsx": full_path, "obj": {geo_name: full_path, ...}}
        """
        main_dir_name = folder_name if folder_name else scene_base_name
        ae_dir_name = "{base}_afterEffects_{ver}".format(
            base=scene_base_name, ver=version_str)
        ae_dir = os.path.join(export_root, main_dir_name, ae_dir_name)
        jsx_name = "{base}_ae_{ver}.jsx".format(
            base=scene_base_name, ver=version_str
        )
        paths = {"jsx": os.path.join(ae_dir, jsx_name), "obj": {}}
        for geo_name in geo_names:
            obj_name = "{base}_{geo}_{ver}.obj".format(
                base=scene_base_name, ver=version_str,
                geo=FolderManager.ae_geo_token(geo_name)
            )
            paths["obj"][geo_name] = os.path.join(ae_dir, obj_name)
        return paths

    @staticmethod
    def ae_geo_token(geo_name):
        """The part of an AE OBJ file name that comes from the node.

        Strips the DAG path but keeps the namespace (':' -> '_') so geos
        with the same short name in different namespaces don't collide
        on the same OBJ file name.
        """
        return geo_name.rsplit("|", 1)[-1].replace(":", "_")

    @staticmethod
    def ensure_ae_directories(ae_paths):
        """Create the AE subfolder if needed."""
        ae_dir = os.path.dirname(ae_paths["jsx"])
        if not os.path.exists(ae_dir):
            os.makedirs(ae_dir)

    @staticmethod
    def resolve_versioned_dir(export_root, scene_base_name, version_str):
        """Ensure the export directory exists.

        The folder name is the user-supplied export name (scene_base_name).

        Returns:
            str: Path to the export directory.
        """
        target_dir = os.path.join(export_root, scene_base_name)
        return target_dir

    @staticmethod
    def resolve_ae_dir(parent_dir, scene_base_name, version_str):
        """Ensure the AE export subdirectory exists.

        Returns:
            str: Path to the AE directory.
        """
        target_name = "{base}_afterEffects_{ver}".format(
            base=scene_base_name, ver=version_str)
        target_dir = os.path.join(parent_dir, target_name)

        return target_dir


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# QC Face Track Crown
# ---------------------------------------------------------------------------

def _qc_set_curve_display(crv, color_index=17, line_width=2.0,
                          template=False):
    """Apply display overrides to NURBS curve shapes."""
    shapes = cmds.listRelatives(crv, s=True, f=True) or []
    for s in shapes:
        if cmds.nodeType(s) != "nurbsCurve":
            continue
        try:
            cmds.setAttr("{}.overrideEnabled".format(s), 1)
            cmds.setAttr("{}.overrideColor".format(s),
                         int(color_index))
        except Exception:
            pass
        if cmds.attributeQuery("lineWidth", n=s, exists=True):
            try:
                cmds.setAttr("{}.lineWidth".format(s),
                             float(line_width))
            except Exception:
                pass
    if template:
        try:
            cmds.setAttr("{}.template".format(crv), 1)
        except Exception:
            pass


def _qc_make_closed_curve(points, name):
    """Create a closed degree-3 NURBS curve from *points*."""
    if points[0] != points[-1]:
        points = list(points) + [points[0]]
    crv = cmds.curve(d=3, p=points, name=name)
    closed = cmds.closeCurve(crv, ch=False, rpo=True, ps=True)
    if isinstance(closed, (list, tuple)) and closed:
        for item in reversed(closed):
            if (cmds.objExists(item)
                    and cmds.nodeType(item) == "transform"):
                crv = item
                break
    return crv


def _qc_object_bbox(node):
    """Return *node*'s own mesh bbox in OBJECT space as
    ``(xmin, ymin, zmin, xmax, ymax, zmax)``.

    Read from each shape's ``.boundingBoxMin/.boundingBoxMax``, which is
    measured in the transform's own space.  That matters for the crown:
    the box does not inflate or shift when the head is rotated (an
    ``exactWorldBoundingBox`` is world axis-aligned, so a head rolled 45
    degrees measured ~40% wider and sat ~1 unit higher), it excludes the
    transform's scale, and it covers this transform's shapes only -- so
    hair, neck or body meshes parented under the head no longer drag the
    centre off.  It still reflects deformation, so a blendshaped or
    skinned head measures correctly at whatever frame it is read on.
    """
    shapes = [
        s for s in (cmds.listRelatives(
            node, shapes=True, type="mesh", fullPath=True) or [])
        if not cmds.getAttr(s + ".intermediateObject")
    ]
    if not shapes:
        raise RuntimeError(
            "'{}' has no renderable mesh shape to measure.".format(node))
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for shp in shapes:
        bmin = cmds.getAttr(shp + ".boundingBoxMin")[0]
        bmax = cmds.getAttr(shp + ".boundingBoxMax")[0]
        for i in range(3):
            lo[i] = min(lo[i], bmin[i])
            hi[i] = max(hi[i], bmax[i])
    return tuple(lo) + tuple(hi)


def create_qc_crown(name="QC_head", radius=14.0, height=0.0,
                     ring_points=20, spike_len=4.0, spike_count=8,
                     add_crosshair=True, add_vertical_prongs=True,
                     prong_len=6.0, color_index=17, line_width=2.0,
                     template=False):
    """Build the QC crown curve group used for face track playblasts."""
    ring_points = max(8, int(ring_points))
    spike_count = max(4, int(spike_count))
    radius = float(radius)
    height = float(height)
    spike_len = float(spike_len)
    prong_len = float(prong_len)

    grp = cmds.group(em=True, name="{}_GRP".format(name))
    cmds.setAttr("{}.translateY".format(grp), height)

    # Base ring (XZ plane)
    ring_pts = []
    for i in range(ring_points):
        ang = 2.0 * math.pi * (i / float(ring_points))
        ring_pts.append(
            (math.cos(ang) * radius, 0.0,
             math.sin(ang) * radius))
    ring = _qc_make_closed_curve(ring_pts,
                                 "{}_ring_CRV".format(name))
    cmds.parent(ring, grp)

    # Spiky ring
    spike_indices = set(
        int(round((s / float(spike_count)) * ring_points))
        % ring_points for s in range(spike_count))
    spike_pts = []
    for i in range(ring_points):
        ang = 2.0 * math.pi * (i / float(ring_points))
        base = (math.cos(ang) * radius, 0.0,
                math.sin(ang) * radius)
        if i in spike_indices:
            spike = (math.cos(ang) * (radius + spike_len), 0.0,
                     math.sin(ang) * (radius + spike_len))
            spike_pts.append(base)
            spike_pts.append(spike)
        else:
            spike_pts.append(base)
    spiky = _qc_make_closed_curve(spike_pts,
                                  "{}_spiky_CRV".format(name))
    cmds.parent(spiky, grp)

    # Crosshair + center square
    if add_crosshair:
        cs = radius * 0.35
        xline = cmds.curve(
            d=1, p=[(-cs, 0, 0), (cs, 0, 0)],
            name="{}_X_CRV".format(name))
        zline = cmds.curve(
            d=1, p=[(0, 0, -cs), (0, 0, cs)],
            name="{}_Z_CRV".format(name))
        cmds.parent(xline, zline, grp)
        sq = radius * 0.12
        square = _qc_make_closed_curve(
            [(-sq, 0, -sq), (sq, 0, -sq),
             (sq, 0, sq), (-sq, 0, sq)],
            "{}_centerSquare_CRV".format(name))
        cmds.parent(square, grp)

    # Vertical prongs (Y-axis)
    if add_vertical_prongs:
        pr = radius * 0.75
        prongs = []
        for x, z, label in [(pr, 0, "E"), (-pr, 0, "W"),
                             (0, pr, "N"), (0, -pr, "S")]:
            p = cmds.curve(
                d=1,
                p=[(x, -prong_len * 0.5, z),
                   (x, prong_len * 0.5, z)],
                name="{}_prong{}_CRV".format(name, label))
            prongs.append(p)
        cmds.parent(prongs, grp)

    # Apply display overrides
    kids = cmds.listRelatives(
        grp, c=True, type="transform", f=True) or []
    for k in kids:
        shapes = cmds.listRelatives(k, s=True, f=True) or []
        if any(cmds.nodeType(s) == "nurbsCurve" for s in shapes):
            _qc_set_curve_display(
                k, color_index=color_index,
                line_width=line_width, template=template)

    cmds.select(grp)
    return grp


def create_qc_crown_from_mesh(name="QC_head", pad=1.25,
                               spike_len_ratio=0.25,
                               ring_points=24, spike_count=8,
                               color_index=17, line_width=2.0,
                               template=False, add_crosshair=True,
                               add_vertical_prongs=True,
                               y_fraction=2.5 / 3.0):
    """Create a QC crown sized and constrained to the selected mesh.

    Select the KeenTools-tracked head mesh TRANSFORM (the animated
    mesh) first, then call this.

    The crown is measured, built and placed entirely in the HEAD's own
    frame: the ring lies in the head's local XZ plane, centred on its
    local X/Z and set ``y_fraction`` of the way up its local Y.  A head
    that is tilted on the frame this runs on therefore gets a crown
    tilted with it, instead of a world-level ring frozen at an angle.

    A single parentConstraint (not point + orient) carries it: a point
    constraint holds its offset along WORLD axes and ignores the
    target's rotation, so the crown used to stay parked above the head's
    pivot while the skull turned out from under it -- measured at 7.65
    units of slip for a 10-unit offset at 45 degrees.

    Returns:
        tuple: (group, parentConstraint)
    """
    sel = cmds.ls(sl=True, long=True) or []
    if not sel:
        raise RuntimeError(
            "Select the tracked head mesh transform, then run again.")
    if len(sel) != 1:
        raise RuntimeError(
            "Select only ONE node: the tracked head mesh transform.")

    head = sel[0]
    xmin, ymin, zmin, xmax, ymax, zmax = _qc_object_bbox(head)
    radius = (max(xmax - xmin, zmax - zmin) * 0.5) * float(pad)
    head_h = max(1e-6, ymax - ymin)
    spike_len = max(0.05, radius * float(spike_len_ratio))
    y_fraction = max(0.0, min(1.0, float(y_fraction)))
    # Offset from the head's own pivot, in the head's own axes.
    crown_offset = [
        (xmin + xmax) * 0.5,
        ymin + head_h * y_fraction,
        (zmin + zmax) * 0.5,
    ]

    grp = create_qc_crown(
        name=name, radius=radius, height=0.0,
        ring_points=ring_points, spike_len=spike_len,
        spike_count=spike_count, add_crosshair=add_crosshair,
        add_vertical_prongs=add_vertical_prongs,
        prong_len=max(0.05, radius * 0.45),
        color_index=color_index, line_width=line_width,
        template=template)

    # Land the group ON the head (its full world matrix, so the ring
    # inherits the head's orientation and scale), then slide it up the
    # head's own axes.  objectSpace so the offset -- which is in the
    # unscaled object-space units the bbox was measured in -- is scaled
    # and rotated into place by that matrix.
    cmds.xform(grp, worldSpace=True, matrix=cmds.xform(
        head, query=True, worldSpace=True, matrix=True))
    cmds.xform(grp, objectSpace=True, relative=True,
               translation=crown_offset)

    # The mesh transform has animCurves on TRS from the face tracking
    # solve -- the constraint follows this animation.
    pac = cmds.parentConstraint(head, grp, mo=True)[0]

    cmds.select(grp)
    return grp, pac


# Exporter
# ---------------------------------------------------------------------------
class Exporter(object):
    """Handles exporting to each format."""

    def __init__(self, log_callback, keep_clip=False):
        self.log = log_callback
        # Bypass Clipping Plane Ctrl: never write, or lock, the near and
        # far clip of the artist's cameras.
        self.keep_clip = keep_clip
        # One-shot latch so an unrecognized scene time unit is
        # reported once per export, not once per _get_fps() call.
        self._fps_warned = False

    def _trace(self, message):
        """Technical progress breadcrumb  -- goes to the Script Editor
        only, not the in-tool status window.  The status window stays
        broad (deliverable-level updates and errors); these finer steps
        are still there for diagnostics when something fails."""
        sys.stderr.write("{} {}\n".format(LOG_PREFIX, message))

    def _log_error(self, tag, exception):
        """Dump a verbose, readable error report to Maya's Script Editor
        (stderr shows as red text) so the artist can copy/paste it for
        support.  The in-tool UI log is kept short."""
        tb_str = traceback.format_exc()
        ffmpeg_path = self._find_ffmpeg()
        ffmpeg_ver = "not found"
        if ffmpeg_path:
            try:
                _r = subprocess.run(
                    [ffmpeg_path, "-version"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=5,
                    encoding="utf-8", errors="replace",
                    creationflags=getattr(
                        subprocess, "CREATE_NO_WINDOW", 0))
                first_line = _r.stdout.split("\n")[0].strip()
                ffmpeg_ver = first_line or ffmpeg_path
            except Exception:
                ffmpeg_ver = ffmpeg_path
        divider = "=" * 60
        sys.stderr.write(
            "\n{div}\n"
            "  Export Genie {ver}   --  {tag} FAILED\n"
            "{div}\n"
            "\n"
            "  Error  : {err}\n"
            "  ffmpeg : {ffmpeg}\n"
            "\n"
            "  Traceback (most recent call last):\n"
            "{tb}\n"
            "{div}\n\n".format(
                div=divider, ver=TOOL_VERSION, tag=tag.upper(),
                err=exception, ffmpeg=ffmpeg_ver, tb=tb_str)
        )

    def _validate_playblast_format(self):
        """Multi-layer diagnostic for .mov playblast format availability.

        Returns:
            tuple: (pb_format, diagnostics) where pb_format is
                   "avfoundation", "qt", or None; diagnostics is a
                   list of human-readable strings.
        """
        diag = []

        # Layer 1: Query Maya for available formats
        available_formats = cmds.playblast(
            format=True, query=True
        ) or []

        pb_format = None
        if "avfoundation" in available_formats:
            pb_format = "avfoundation"
            diag.append("Movie format OK (AVFoundation).")
        elif "qt" in available_formats:
            pb_format = "qt"
            diag.append("Movie format OK (QuickTime).")
        else:
            diag.append("No .mov movie format detected by Maya.")

        # Layer 2 & 3: Windows-only registry and DLL checks
        if sys.platform == "win32":
            qt_info = self._check_quicktime_windows()
            if qt_info["registry_found"]:
                ver = qt_info.get("version_str", "unknown")
                diag.append(
                    "QuickTime version {} is installed.".format(ver))
            else:
                diag.append("QuickTime is NOT installed on this machine.")

            if qt_info["qts_found"]:
                diag.append("QuickTime core files found on disk.")
            elif qt_info["registry_found"]:
                diag.append(
                    "QuickTime core files are MISSING from disk "
                    "(incomplete install).")

        return pb_format, diag

    @staticmethod
    def _check_quicktime_windows():
        """Check Windows registry and disk for QuickTime installation.

        Returns dict with keys: registry_found, install_dir,
        version_str, qts_found, qts_path.
        """
        info = {
            "registry_found": False,
            "install_dir": None,
            "version_str": None,
            "qts_found": False,
            "qts_path": None,
        }
        try:
            import winreg
        except ImportError:
            return info

        # Try multiple registry views (32-bit redirect on 64-bit Windows)
        for access_flag in (
            winreg.KEY_READ | winreg.KEY_WOW64_32KEY,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            winreg.KEY_READ,
        ):
            try:
                key = winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Apple Computer, Inc.\QuickTime",
                    0, access_flag,
                )
                info["registry_found"] = True
                try:
                    install_dir, _ = winreg.QueryValueEx(
                        key, "InstallDir")
                    info["install_dir"] = install_dir
                except (FileNotFoundError, OSError):
                    pass
                try:
                    version_raw, _ = winreg.QueryValueEx(
                        key, "Version")
                    major = (version_raw >> 24) & 0xFF
                    minor = (version_raw >> 20) & 0x0F
                    patch = (version_raw >> 16) & 0x0F
                    info["version_str"] = "{}.{}.{}".format(
                        major, minor, patch)
                except (FileNotFoundError, OSError):
                    pass
                winreg.CloseKey(key)
                break
            except (FileNotFoundError, OSError):
                continue

        # Check for QuickTime.qts on disk
        search_dirs = []
        if info["install_dir"]:
            search_dirs.append(info["install_dir"])
        search_dirs.extend([
            r"C:\Program Files (x86)\QuickTime",
            r"C:\Program Files\QuickTime",
        ])
        for candidate in search_dirs:
            qts = os.path.join(candidate, "QTSystem", "QuickTime.qts")
            if os.path.isfile(qts):
                info["qts_found"] = True
                info["qts_path"] = qts
                if not info["install_dir"]:
                    info["install_dir"] = candidate
                break

        return info

    @staticmethod
    def _find_ffmpeg():
        """Locate the bundled ffmpeg executable.

        The expected layout after install is::

            {scripts_dir}/ExportGenie.py
            {scripts_dir}/bin/win/ffmpeg.exe      (Windows)
            {scripts_dir}/bin/mac/ffmpeg           (macOS)

        Searches Maya's user scripts directory first (the installed
        location), then falls back to the directory containing this
        file.  This avoids using an uninstalled copy from e.g.
        Downloads that may lack execute permissions.

        Returns:
            str or None: Absolute path to ffmpeg if found.
        """
        cached = getattr(Exporter, "_ffmpeg_path_cache", "unset")
        if cached != "unset":
            return cached
        result = Exporter._find_ffmpeg_uncached()
        Exporter._ffmpeg_path_cache = result
        return result

    @staticmethod
    def _find_ffmpeg_uncached():
        if sys.platform == "win32":
            rel = os.path.join("bin", "win", "ffmpeg.exe")
        elif sys.platform == "darwin":
            rel = os.path.join("bin", "mac", "ffmpeg")
        else:
            return None

        # 1. Installed location (Maya scripts dir)
        try:
            maya_scripts = os.path.join(
                cmds.internalVar(userAppDir=True), "scripts")
            candidate = os.path.join(maya_scripts, rel)
            if os.path.isfile(candidate) and os.access(
                    candidate, os.X_OK):
                return candidate
        except Exception:
            pass

        # 2. Fallback: relative to this source file
        scripts_dir = os.path.dirname(os.path.abspath(__file__))
        if os.path.basename(scripts_dir) == "__pycache__":
            scripts_dir = os.path.dirname(scripts_dir)
        candidate = os.path.join(scripts_dir, rel)
        if os.path.isfile(candidate):
            return candidate

        return None

    @staticmethod
    def _has_drawtext():
        """Return True if the bundled ffmpeg supports the drawtext filter."""
        ffmpeg_path = Exporter._find_ffmpeg()
        if not ffmpeg_path:
            return False
        cache = getattr(Exporter, "_drawtext_cache", None)
        if cache is None:
            cache = Exporter._drawtext_cache = {}
        if ffmpeg_path in cache:
            return cache[ffmpeg_path]
        try:
            result = subprocess.run(
                [ffmpeg_path, "-hide_banner", "-filters"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8", errors="replace",
                timeout=10,
                creationflags=getattr(
                    subprocess, "CREATE_NO_WINDOW", 0),
            )
            cache[ffmpeg_path] = "drawtext" in result.stdout
        except Exception:
            cache[ffmpeg_path] = False
        return cache[ffmpeg_path]

    @staticmethod
    def _encode_timeout(n_frames):
        """Timeout (s) for an encode of *n_frames* frames.

        A flat 600 s killed legitimate long 4K encodes; scale with
        the sequence length instead.
        """
        try:
            return max(600, int(n_frames) * 2)
        except Exception:
            return 600

    @staticmethod
    def _run_ffmpeg(cmd, filter_complex=None, log_prefix="ffmpeg",
                    timeout=600):
        """Run an ffmpeg command with a filter_complex graph.

        On Windows, writes the filter to a temp script file and
        uses ``-filter_complex_script`` to avoid colon-escaping
        issues with font paths.  On macOS/Linux, passes the filter
        inline via ``-filter_complex`` (no escaping issues).

        The filter args are inserted just before ``-map`` so ffmpeg
        sees them before output options.

        Returns:
            subprocess.CompletedProcess
        """
        import tempfile as _tf

        script_path = None
        try:
            if filter_complex:
                if sys.platform == "win32":
                    # Windows: write to temp file to avoid colon
                    # escaping issues with fontfile paths.
                    fd, script_path = _tf.mkstemp(
                        suffix=".txt", prefix="ffmpeg_filter_")
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(filter_complex)
                    fc_args = ["-filter_complex_script",
                               script_path]
                else:
                    # macOS / Linux: pass inline.
                    fc_args = ["-filter_complex", filter_complex]

                if "-map" in cmd:
                    idx = cmd.index("-map")
                    cmd[idx:idx] = fc_args
                else:
                    cmd.extend(fc_args)

            sys.stderr.write("{} cmd: {}\n".format(
                log_prefix, " ".join(cmd)))

            result = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8", errors="replace",
                timeout=timeout,
                creationflags=getattr(
                    subprocess, "CREATE_NO_WINDOW", 0),
            )
            return result
        finally:
            if script_path:
                try:
                    os.remove(script_path)
                except Exception:
                    pass

    @staticmethod
    def _get_image_resolution(file_path):
        """Return (width, height) by reading the header of an image file.

        Supports EXR, PNG, JPEG, TIFF, DPX, SGI/RGB and BMP  -- the
        common plate formats used in VFX.  Only reads the first few
        hundred bytes (no pixel data), so it is fast even for large
        files.  Returns None on failure.
        """
        try:
            # 64 KB covers EXR headers with large channel lists /
            # metadata; a 1 KB read silently missed dataWindow on
            # multi-channel production plates.
            with open(file_path, 'rb') as f:
                header = f.read(65536)
            if len(header) < 8:
                return None

            # --- EXR (magic 0x01312F76) ---
            if header[:4] == b'\x76\x2f\x31\x01':
                pos = 8  # skip magic + version
                while pos < len(header) - 1:
                    end = header.index(b'\x00', pos)
                    attr_name = header[pos:end].decode('ascii', errors='replace')
                    pos = end + 1
                    if not attr_name:
                        break
                    end = header.index(b'\x00', pos)
                    pos = end + 1  # skip type name
                    attr_size = struct.unpack('<I', header[pos:pos + 4])[0]
                    pos += 4
                    # displayWindow is the image's format; dataWindow
                    # is only the stored pixels (a bbox or overscan).
                    if attr_name == 'displayWindow':
                        xmin, ymin, xmax, ymax = struct.unpack(
                            '<iiii', header[pos:pos + 16])
                        return (xmax - xmin + 1, ymax - ymin + 1)
                    pos += attr_size
                return None

            # --- PNG (magic 89 50 4E 47) ---
            if header[:4] == b'\x89PNG':
                w = struct.unpack('>I', header[16:20])[0]
                h = struct.unpack('>I', header[20:24])[0]
                return (w, h)

            # --- JPEG (magic FF D8 FF) ---
            if header[:2] == b'\xff\xd8':
                # Re-open and scan for SOF marker
                with open(file_path, 'rb') as f:
                    f.read(2)  # skip SOI
                    while True:
                        marker = f.read(2)
                        if len(marker) < 2 or marker[0:1] != b'\xff':
                            return None
                        m = marker[1]
                        if isinstance(m, int):
                            mval = m
                        else:
                            mval = ord(m)
                        if mval == 0xD9:  # EOI
                            return None
                        seg_len = struct.unpack('>H', f.read(2))[0]
                        # SOF0–SOF3
                        if mval in (0xC0, 0xC1, 0xC2, 0xC3):
                            f.read(1)  # precision
                            h = struct.unpack('>H', f.read(2))[0]
                            w = struct.unpack('>H', f.read(2))[0]
                            return (w, h)
                        f.read(seg_len - 2)

            # --- TIFF (II or MM) ---
            if header[:2] in (b'II', b'MM'):
                big = header[:2] == b'MM'
                fmt = '>' if big else '<'
                ifd_off = struct.unpack(fmt + 'I', header[4:8])[0]
                with open(file_path, 'rb') as f:
                    f.seek(ifd_off)
                    n_entries = struct.unpack(
                        fmt + 'H', f.read(2))[0]
                    w = h = None
                    for _ in range(n_entries):
                        entry = f.read(12)
                        if len(entry) < 12:
                            break
                        tag, typ = struct.unpack(fmt + 'HH', entry[:4])
                        # A SHORT (type 3) sits in the first two bytes
                        # of the value field; reading four bytes is
                        # only right for little-endian files.
                        if typ == 3:
                            val = struct.unpack(fmt + 'H', entry[8:10])[0]
                        else:
                            val = struct.unpack(fmt + 'I', entry[8:12])[0]
                        if tag == 256:
                            w = val
                        elif tag == 257:
                            h = val
                    if w and h:
                        return (w, h)

            # --- DPX (magic 0x53445058 or 0x58504453) ---
            if header[:4] in (b'SDPX', b'XPDS'):
                big = header[:4] == b'SDPX'
                fmt = '>II' if big else '<II'
                w, h = struct.unpack(fmt, header[772:780])
                if 0 < w < 65536 and 0 < h < 65536:
                    return (w, h)

            # --- BMP (magic "BM") ---
            if header[:2] == b'BM':
                w = struct.unpack('<i', header[18:22])[0]
                h = abs(struct.unpack('<i', header[22:26])[0])
                return (w, h)

            # --- SGI / RGB (magic 01 DA) ---
            if header[:2] == b'\x01\xda':
                w = struct.unpack('>H', header[6:8])[0]
                h = struct.unpack('>H', header[8:10])[0]
                return (w, h)

        except Exception:
            return None
        return None

    @staticmethod
    def _get_image_plane_resolution(camera, default=(1920, 1080)):
        """Return (width, height) from the first image plane on *camera*.

        Reads the actual source image file to determine pixel
        dimensions rather than relying on Maya's ``coverageX/Y``
        attributes (which may differ from the true file resolution).
        Falls back to *default* if no image plane is found or the
        file cannot be read.
        """
        if not camera or not cmds.objExists(camera):
            return default
        cam_shapes = cmds.listRelatives(
            camera, shapes=True, type="camera") or []
        for shp in cam_shapes:
            img_planes = cmds.listConnections(
                "{}.imagePlane".format(shp),
                type="imagePlane") or []
            for ip in img_planes:
                ip_shapes = cmds.listRelatives(
                    ip, shapes=True, type="imagePlane") or []
                ip_shape = ip_shapes[0] if ip_shapes else ip
                try:
                    img_path = cmds.getAttr(
                        "{}.imageName".format(ip_shape)) or ""
                    img_path = img_path.strip()
                    if not img_path:
                        continue
                    # The glob + header read below can be slow on
                    # network plate dirs; cache per source path.
                    cache = getattr(
                        Exporter, "_plate_res_cache", None)
                    if cache is None:
                        cache = Exporter._plate_res_cache = {}
                    if cache.get(img_path):
                        return cache[img_path]
                    # Resolve frame tokens (e.g. image.####.exr)
                    # to find an actual file on disk.
                    resolved = Exporter._resolve_image_sequence_path(
                        img_path)
                    res = None
                    if resolved and os.path.isfile(resolved):
                        res = Exporter._get_image_resolution(resolved)
                    if res:
                        # Only successes are cached: a plate that is
                        # missing now may be copied in later this
                        # session.
                        cache[img_path] = res
                        return res
                except Exception:
                    pass
        return default

    @staticmethod
    def _resolve_image_sequence_path(img_path):
        """Resolve a frame-token path to an existing file on disk.

        Handles Maya patterns like ``image.####.exr`` and
        ``image.<f>.exr`` by globbing for the first matching frame
        file.  Returns *img_path* unchanged if it contains no
        tokens.
        """
        import glob as _glob
        # Replace Maya #### tokens and <f>/<F> tags with a * glob; the
        # rest is escaped, so a "[" or "*" in a folder or file name is
        # matched literally rather than as a glob pattern.
        parts = re.split(r'(#+|<[fF]\d*>)', img_path)
        if len(parts) == 1:
            return img_path  # already a concrete path
        resolved = "".join(
            "*" if i % 2 else _glob.escape(part)
            for i, part in enumerate(parts))
        matches = _glob.glob(resolved)
        return min(matches) if matches else None

    @staticmethod
    def _find_hud_font():
        """Locate a monospace font for ffmpeg drawtext overlay.

        Returns:
            str or None: Absolute path to a .ttf/.ttc font file.
        """
        if sys.platform == "win32":
            candidates = [
                os.path.join(os.environ.get("WINDIR", r"C:\Windows"),
                             "Fonts", "consola.ttf"),
                os.path.join(os.environ.get("WINDIR", r"C:\Windows"),
                             "Fonts", "arial.ttf"),
            ]
        elif sys.platform == "darwin":
            candidates = [
                "/System/Library/Fonts/Menlo.ttc",
                "/System/Library/Fonts/SFNSMono.ttf",
                "/Library/Fonts/Arial.ttf",
                "/System/Library/Fonts/Helvetica.ttc",
            ]
        else:
            candidates = []
        for f in candidates:
            if os.path.isfile(f):
                return f
        return None

    @staticmethod
    def _username_file_path():
        """Absolute path to ``username.txt`` beside this source file.

        The artist-entered username is persisted here so it survives
        across sessions and scene files, and is read at render time.

        Returns:
            str: Path to ``username.txt`` in the scripts folder.
        """
        scripts_dir = os.path.dirname(os.path.abspath(__file__))
        if os.path.basename(scripts_dir) == "__pycache__":
            scripts_dir = os.path.dirname(scripts_dir)
        return os.path.join(scripts_dir, "username.txt")

    @classmethod
    def _get_username(cls):
        """Read the saved username, or ``""`` if none is set.

        Returns:
            str: The stripped username, empty if the file is missing,
                unreadable, or blank.
        """
        try:
            with open(cls._username_file_path(), "rb") as fh:
                raw = fh.read()
        except (IOError, OSError):
            return ""
        # Written as UTF-8 since v25; older Windows builds wrote cp1252.
        try:
            return raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            return raw.decode("cp1252", "replace").strip()

    @classmethod
    def _set_username(cls, name):
        """Persist ``name`` to ``username.txt`` (best effort).

        Args:
            name: Username string; surrounding whitespace is stripped.
        """
        try:
            with open(cls._username_file_path(), "w",
                      encoding="utf-8") as fh:
                fh.write((name or "").strip())
        except (IOError, OSError, UnicodeError) as exc:
            sys.stderr.write("Could not save username: {}\n".format(exc))

    # Maya's Attribute Editor "Notes" field is stored in a dynamic
    # string attribute named `notes`.  Rigs carry their identity there
    # as labelled lines, e.g. "Name: Daniel" / "Version: 4.0".
    _RIG_NOTE_LABELS = ("Name", "Version")

    @staticmethod
    def _node_notes(node):
        """Return a node's Notes text, or ``""`` when it has none.

        The `notes` attribute only exists once someone has typed into
        the Attribute Editor's Notes field, so a missing attribute is
        the normal case, not an error.
        """
        try:
            if not cmds.attributeQuery("notes", node=node, exists=True):
                return ""
            return cmds.getAttr(node + ".notes") or ""
        except (RuntimeError, ValueError):
            return ""

    @classmethod
    def _parse_rig_notes(cls, notes):
        """Pull the labelled identity lines out of a Notes string.

        Matches ``Name:`` / ``Version:`` case-insensitively and ignores
        any other prose in the field, then re-emits them with the
        canonical label so every rig's burn-in reads the same way.

        Args:
            notes: Raw Notes text (may be empty or None).

        Returns:
            list[str]: e.g. ``["Name: Daniel", "Version: 4.0"]``.
                Empty when the field carries neither label.
        """
        found = []
        for label in cls._RIG_NOTE_LABELS:
            match = re.search(
                r"^[ \t]*{}[ \t]*:[ \t]*(.+?)[ \t\r]*$".format(label),
                notes or "", re.IGNORECASE | re.MULTILINE)
            if match:
                found.append("{}: {}".format(label, match.group(1)))
        return found

    @classmethod
    def _read_rig_note_lines(cls, rig_roots):
        """Read rig identity lines from each rig root's Notes field.

        The notes always live on the rig's root node, so only the roots
        the artist entered are read  -- no descendant search.

        Args:
            rig_roots: List of rig root transforms (may be empty/None).

        Returns:
            list[str]: Burn-in lines, one group per rig that has notes,
                in the order the rigs were given.
        """
        lines = []
        for root in rig_roots or []:
            if not root or not cmds.objExists(root):
                continue
            lines.extend(cls._parse_rig_notes(cls._node_notes(root)))
        return lines

    @staticmethod
    def _drawtext_text_opt(text):
        """Return a drawtext ``text=...:expansion=none`` option pair that
        burns ``text`` exactly as given.

        The value passes two ffmpeg parsers: the filtergraph parser
        (special: backslash ' [ ] , ;) and then the filter-option parser
        (special: backslash ' :). Escaping for both, unquoted, is the
        documented way to pass arbitrary text; a quoted value cannot hold
        an apostrophe. expansion=none stops drawtext reading % and
        backslash as expansion syntax.
        """
        opt = "".join("\\" + c if c in "\\':" else c for c in text)
        graph = "".join(
            "\\" + c if c in "\\'[],;" else c for c in opt)
        return "text={}:expansion=none".format(graph)

    def _build_hud_drawtext(self, start_frame, focal_lengths=None,
                            resolution=None, plate_name=None,
                            rig_lines=None):
        """Build ffmpeg drawtext filter chain for metadata overlay.

        Returns a filter fragment (no leading/trailing semicolons)
        that reads from ``[pre_hud]`` and writes to ``[out]``.

        Args:
            start_frame: First frame number (int).
            focal_lengths: Per-frame camera focal lengths in mm, one
                entry per rendered frame starting at start_frame, or
                None when no camera focal length is available.  A zoom
                yields a changing list, so the burned-in FL is emitted
                as one drawtext per run of equal values, each gated
                with ``enable=between(n,...)``.  A static lens collapses
                to a single ungated drawtext.
            plate_name: Plate identifier (e.g. SHOT_pl01_raw_v01) to
                burn at the top-left. Empty/None -> no plate HUD.
            rig_lines: Rig identity lines read from the rig roots' Notes
                fields (see _read_rig_note_lines), stacked at the
                top-right. Empty/None -> no rig HUD.

        Returns:
            str: drawtext filter chain string.
        """
        font_path = self._find_hud_font()
        # Common options: white text, drop shadow, large font
        font_opts = (
            "fontsize=32"
            ":fontcolor=white"
            ":shadowcolor=black@0.6"
            ":shadowx=2:shadowy=2"
        )
        if font_path:
            # Double-escape the colon for ffmpeg's two-level parsing:
            # Level 2 (filtergraph): \\: → \:
            # Level 1 (filter option): \: → :
            escaped = font_path.replace("\\", "/").replace(
                ":", "\\\\:")
            font_opts = "fontfile={}:{}".format(escaped, font_opts)

        start = int(start_frame)

        # Bottom-left: frame number (4-digit padded)
        frame_dt = (
            "drawtext={opts}"
            ":text='%{{eif\\:n+{start}\\:d\\:4}}'"
            ":x=30:y=h-th-30"
        ).format(opts=font_opts, start=start)

        # Bottom-right: FL | resolution | fps | version | datetime
        now_str = datetime.datetime.now().strftime(
            "%Y-%m-%d %H:%M")
        # The scene rate is burned in because the show is no longer
        # locked to 24: the movie's own playback rate is otherwise
        # invisible in review, so a mis-set scene unit would only
        # show up as an off-speed dailies play.
        fps = self._get_fps()

        def meta_text(focal_length):
            parts = []
            if focal_length is not None:
                parts.append("FL {:.1f}mm".format(focal_length))
            res = resolution or (1920, 1080)
            parts.append("{}x{}".format(res[0], res[1]))
            parts.append("{:g} fps".format(fps))
            parts.append("{} {}".format(TOOL_NAME, TOOL_VERSION))
            parts.append(now_str)
            return "   ".join(parts)

        # Group the per-frame focal lengths into runs of equal value
        # (rounded to the burned-in 0.1mm precision) so a static lens
        # costs one drawtext and a zoom costs one per distinct value.
        # Each run is (focal_length, first_index, last_index) where the
        # indices are 0-based offsets into the rendered frames, matching
        # ffmpeg's frame counter `n`.
        # ffmpeg initializes every drawtext instance and pushes each
        # frame through the whole chain, so a continuous zoom (one run
        # per frame) makes encode cost O(frames x runs) and can blow
        # the filtergraph size.  Coarsen precision, then bucket, to
        # keep the run count bounded.
        max_runs = 60

        def group_runs(values):
            out = []
            i = 0
            while i < len(values):
                j = i
                while j + 1 < len(values) and values[j + 1] == values[i]:
                    j += 1
                out.append((values[i], i, j))
                i = j + 1
            return out

        fl = list(focal_lengths or [])
        runs = group_runs([round(f, 1) for f in fl])
        if len(runs) > max_runs:
            runs = group_runs([float(round(f)) for f in fl])
        if len(runs) > max_runs:
            seg = -(-len(fl) // max_runs)  # ceil division
            runs = [
                (round(fl[s], 1), s, min(s + seg, len(fl)) - 1)
                for s in range(0, len(fl), seg)
            ]
        if not runs:
            runs = [(None, None, None)]

        meta_dts = []
        for focal_length, first, last in runs:
            meta_dt = (
                "drawtext={opts}:{text}"
                ":x=w-tw-30:y=h-th-30"
            ).format(opts=font_opts,
                     text=self._drawtext_text_opt(
                         meta_text(focal_length)))
            if len(runs) > 1:
                meta_dt += ":enable='between(n,{},{})'".format(first, last)
            meta_dts.append(meta_dt)
        meta_dt = ",".join(meta_dts)

        # Top-left: plate name + artist username. The username is read
        # from username.txt at render time so it reflects the latest
        # saved value.
        plate_dt = None
        username = self._get_username()
        top_left = plate_name or ""
        if username:
            top_left = (
                "{}   |   {}".format(top_left, username)
                if top_left else username
            )
        if top_left:
            plate_dt = (
                "drawtext={opts}:{text}:x=30:y=30"
            ).format(opts=font_opts,
                     text=self._drawtext_text_opt(top_left))

        # Top-right: rig name / version from the rig roots' Notes,
        # stacked one line per entry. Each line is right-aligned on its
        # own width so the block stays flush with the frame edge.
        rig_dts = [
            (
                "drawtext={opts}:{text}:x=w-tw-30:y={y}"
            ).format(opts=font_opts, text=self._drawtext_text_opt(line),
                     y=30 + i * HUD_LINE_SPACING)
            for i, line in enumerate(rig_lines or [])
        ]

        chain = "{frame},{meta}".format(frame=frame_dt, meta=meta_dt)
        if plate_dt:
            chain = "{plate},{rest}".format(plate=plate_dt, rest=chain)
        if rig_dts:
            chain = "{rig},{rest}".format(
                rig=",".join(rig_dts), rest=chain)
        return "[pre_hud]{}[out]".format(chain)

    def _build_frame_overlay_drawtext(self, start_frame, shot_name=None,
                                      warn_text=None):
        """Build the QC movie's minimal burn-ins.

        Burns the current frame (4-digit padded) into the lower-right
        corner at a size that stays legible at review resolution, plus
        the shot name at the top-left.  This is the witness/QC
        counterpart to the full metadata HUD -- it carries no other
        burn-ins.

        ``warn_text`` (e.g. a scaled-camera notice) burns top-right in
        red. None -- the normal case -- draws nothing there at all.

        Returns a plain-vf drawtext fragment (no [pre_hud]/[out] stream
        labels).
        """
        font_path = self._find_hud_font()

        def build_opts(fontsize, color="white"):
            opts = (
                "fontsize={}"
                ":fontcolor={}"
                ":shadowcolor=black@0.6"
                ":shadowx=3:shadowy=3"
            ).format(fontsize, color)
            if font_path:
                # Double-escape the colon (matches _build_hud_drawtext).
                escaped = font_path.replace("\\", "/").replace(
                    ":", "\\\\:")
                opts = "fontfile={}:{}".format(escaped, opts)
            return opts

        # Frame number is larger than the metadata HUD's 32px so it reads
        # clearly on the witness QC movie; the shot name sits a step under
        # it -- big enough to read at review resolution, small enough that
        # a long name does not run across the frame.
        opts = build_opts(64)
        start = int(start_frame)
        frame_dt = (
            "drawtext={opts}"
            ":text='%{{eif\\:n+{start}\\:d\\:4}}'"
            ":x=w-tw-30:y=h-th-30"
        ).format(opts=opts, start=start)
        parts = []
        if shot_name:
            parts.append(
                "drawtext={opts}:{text}:x=30:y=30".format(
                    opts=build_opts(48),
                    text=self._drawtext_text_opt(shot_name)))
        if warn_text:
            parts.append(
                "drawtext={opts}:{text}:x=w-tw-30:y=30".format(
                    opts=build_opts(32, "red"),
                    text=self._drawtext_text_opt(warn_text)))
        parts.append(frame_dt)
        return ",".join(parts)

    def _encode_mp4(self, png_dir, png_base, start_frame, output_mp4,
                    show_hud=False, focal_lengths=None,
                    resolution=None, plate_name=None,
                    frame_overlay=False, warn_text=None,
                    rig_lines=None):
        """Encode a PNG image sequence to H.264 .mp4 via bundled ffmpeg.

        Args:
            png_dir: Directory containing the PNG sequence.
            png_base: Base filename without frame number or extension.
            start_frame: First frame number in the sequence.
            output_mp4: Full path to the output .mp4 file.
            show_hud: If True, burn metadata text overlay via drawtext.
            focal_lengths: Per-frame camera focal lengths in mm (for
                the HUD), one entry per rendered frame.
            frame_overlay: If True (and show_hud is False), burn only a
                large frame-number counter in the lower-right corner
                plus plate_name at the top-left -- used for the
                HUD-less witness QC movie.
            warn_text: With frame_overlay, a warning (e.g. a scaled
                camera) burned top-right in red. None draws nothing.
            rig_lines: With show_hud, rig identity lines burned at the
                top-right (see _build_hud_drawtext).

        Returns:
            bool: True if encoding succeeded.
        """
        ffmpeg_path = self._find_ffmpeg()
        if not ffmpeg_path:
            self.log(
                "ffmpeg not found. See Script Editor.")
            return False

        fps = self._get_fps()
        seq_pattern = os.path.join(
            png_dir, "{}.%04d.png".format(png_base))
        import glob as _glob
        n_frames = len(_glob.glob(os.path.join(
            png_dir, "{}.*.png".format(png_base))))
        timeout = self._encode_timeout(n_frames)

        cmd = [
            ffmpeg_path,
            "-y",
            "-framerate", str(fps),
            "-start_number", str(int(start_frame)),
            "-i", seq_pattern,
        ]

        # Pad to even dimensions -- libx264 requires both width and
        # height to be divisible by 2.
        pad_filter = "pad=ceil(iw/2)*2:ceil(ih/2)*2"

        vf_script = None
        if (show_hud or frame_overlay) and not self._has_drawtext():
            self.log(
                "Burn-ins skipped: this ffmpeg build has no "
                "drawtext filter. The movie has no HUD text.")
        if show_hud and self._has_drawtext():
            hud_filters = self._build_hud_drawtext(
                start_frame, focal_lengths, resolution=resolution,
                plate_name=plate_name, rig_lines=rig_lines)
            # Strip stream labels  -- single-input uses plain vf
            vf_script = pad_filter + "," + hud_filters.replace(
                "[pre_hud]", "").replace("[out]", "")
        elif frame_overlay and self._has_drawtext():
            vf_script = pad_filter + "," + \
                self._build_frame_overlay_drawtext(
                    start_frame, plate_name, warn_text)
        else:
            vf_script = pad_filter

        cmd.extend([
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-profile:v", "high",
            "-level", "4.2",
            "-preset", "ultrafast",
            "-crf", "18",
            "-movflags", "+faststart",
        ])

        self._trace("Encoding MP4...")
        try:
            if sys.platform == "win32":
                # Windows: write filter to temp file to avoid colon
                # escaping issues with fontfile paths.
                import tempfile as _tf
                fd, script_path = _tf.mkstemp(
                    suffix=".txt", prefix="ffmpeg_vf_")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(vf_script)
                    cmd.extend([
                        "-filter_script:v", script_path,
                        output_mp4])
                    sys.stderr.write(
                        "ffmpeg cmd: {}\n".format(
                            " ".join(cmd)))
                    result = subprocess.run(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        encoding="utf-8", errors="replace",
                        timeout=timeout,
                        creationflags=getattr(
                            subprocess,
                            "CREATE_NO_WINDOW", 0),
                    )
                finally:
                    try:
                        os.remove(script_path)
                    except Exception:
                        pass
            else:
                # macOS / Linux: pass filter inline.
                cmd.extend(["-vf", vf_script, output_mp4])
                sys.stderr.write(
                    "ffmpeg cmd: {}\n".format(
                        " ".join(cmd)))
                result = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8", errors="replace",
                    timeout=timeout,
                    creationflags=getattr(
                        subprocess,
                        "CREATE_NO_WINDOW", 0),
                )
            if result.returncode != 0:
                sys.stderr.write(
                    "ffmpeg failed (exit {}):\n{}\n".format(
                        result.returncode, result.stderr))
                self.log(
                    "MP4 encoding failed. See Script Editor.")
                return False
            self._trace("MP4 encoding complete.")
            return True
        except subprocess.TimeoutExpired:
            self.log("MP4 encoding timed out. See Script Editor.")
            return False
        except Exception as e:
            sys.stderr.write("ffmpeg exception: {}\n".format(e))
            self.log("MP4 encoding error. See Script Editor.")
            return False

    def _encode_composite(self, plate_dir, plate_base,
                          color_dir, color_base,
                          matte_dir, matte_base,
                          start_frame, output_path,
                          opacity=1.0, png_output=False,
                          show_hud=False, focal_lengths=None,
                          resolution=None,
                          crown_dir=None, crown_base=None,
                          wireframe_dir=None, wireframe_base=None,
                          wireframe_opacity=0.9,
                          wireframe_color=(0.6, 0.1, 0.1),
                          plate_name=None, rig_lines=None):
        """Composite passes (plate, color, matte, optional crown, optional wireframe) via ffmpeg.

        Uses the matte as an alpha channel on the solid-color pass,
        then overlays it on the plate.  When crown_dir/crown_base are
        provided, an input with the QC spline crown on black is
        screen-blended on top.  When wireframe_dir/wireframe_base are
        provided, an input with the front-facing wireframe on black is
        screen-blended as the top layer.

        Returns:
            bool: True if encoding succeeded.
        """
        ffmpeg_path = self._find_ffmpeg()
        if not ffmpeg_path:
            self.log("ffmpeg not found  -- cannot composite.")
            return False

        fps = self._get_fps()
        plate_pattern = os.path.join(
            plate_dir, "{}.%04d.png".format(plate_base))
        color_pattern = os.path.join(
            color_dir, "{}.%04d.png".format(color_base))
        matte_pattern = os.path.join(
            matte_dir, "{}.%04d.png".format(matte_base))

        start_num = str(int(start_frame))

        # Build filter: matte -> alpha on color -> overlay on plate
        opacity_val = max(0.0, min(1.0, opacity))

        cmd = [
            ffmpeg_path, "-y",
            "-framerate", str(fps),
            "-start_number", start_num,
            "-i", plate_pattern,
            "-framerate", str(fps),
            "-start_number", start_num,
            "-i", color_pattern,
            "-framerate", str(fps),
            "-start_number", start_num,
            "-i", matte_pattern,
        ]

        next_input_idx = 3
        crown_idx = None
        wireframe_idx = None
        if crown_dir and crown_base:
            crown_pattern = os.path.join(
                crown_dir, "{}.%04d.png".format(crown_base))
            cmd.extend([
                "-framerate", str(fps),
                "-start_number", start_num,
                "-i", crown_pattern,
            ])
            crown_idx = next_input_idx
            next_input_idx += 1
        if wireframe_dir and wireframe_base:
            wf_pattern = os.path.join(
                wireframe_dir, "{}.%04d.png".format(wireframe_base))
            cmd.extend([
                "-framerate", str(fps),
                "-start_number", start_num,
                "-i", wf_pattern,
            ])
            wireframe_idx = next_input_idx
            next_input_idx += 1

        # Base composite: matte -> alpha on color -> overlay on plate.
        # Wireframe (if any) goes on first so crown sits ON TOP.
        base_out = (
            "[out]" if (crown_idx is None
                        and wireframe_idx is None)
            else "[base]")
        filter_complex = (
            "[2:v]format=gray[matte];"
            "[1:v][matte]alphamerge,format=rgba,"
            "colorchannelmixer=aa={opacity:.4f}[fg];"
            "[0:v][fg]overlay=format=auto{base_out}"
        ).format(opacity=opacity_val, base_out=base_out)

        prev_stage = "[base]"
        if wireframe_idx is not None:
            # Alpha-keyed overlay of the wireframe pass.
            #
            # Assumes the wireframe playblast PNG carries a useful
            # alpha channel from the useBackground shader (alpha=1
            # at the front-facing edges, 0 elsewhere). The wireframe
            # RGB is boosted via lutrgb so Maya's dark default
            # wireframe color (~0.2 luma) lands near-white at the
            # edges, then the alpha is scaled by `wireframe_opacity`
            # so the artist controls transparency directly. Final
            # composite is a true alpha-over `overlay`, so edges
            # remain visible even over bright areas of the comp
            # (screen-blend would wash out there).
            #
            # If the playblast turns out NOT to carry meaningful
            # alpha, this will white-wash the whole frame at the
            # configured opacity -- in that case revert to the
            # screen-blend approach (boost RGB, blend=all_mode=
            # screen) which works on RGB-only data.
            wf_op = max(0.1, min(1.0, float(wireframe_opacity)))
            # Maya wireframe luma ~0.2; multiply per channel to land
            # on the requested color (0.2 * 5 = 1.0).
            wf_boost = 5.0
            wf_r = max(0.0, float(wireframe_color[0])) * wf_boost
            wf_g = max(0.0, float(wireframe_color[1])) * wf_boost
            wf_b = max(0.0, float(wireframe_color[2])) * wf_boost
            # Final stage is [out] only if crown won't follow.
            wf_out = (
                "[out]" if crown_idx is None else "[stage1]")
            filter_complex += (
                ";{prev}format=rgba[wf_bg];"
                "[{idx}:v]format=rgba,"
                "lutrgb=r=val*{r}:g=val*{g}:b=val*{b},"
                "colorchannelmixer=aa={op}[wf_fg];"
                "[wf_bg][wf_fg]overlay=format=auto{out}"
            ).format(idx=wireframe_idx, prev=prev_stage,
                     r="{:.3f}".format(wf_r),
                     g="{:.3f}".format(wf_g),
                     b="{:.3f}".format(wf_b),
                     op="{:.3f}".format(wf_op),
                     out=wf_out)
            prev_stage = wf_out
        if crown_idx is not None:
            # Crown overlay -- alpha derived from luma so only the
            # bright curve pixels show through. Always last so it
            # sits ON TOP of the wireframe (and everything else).
            filter_complex += (
                ";[{idx}:v]split[crown_color][crown_luma];"
                "[crown_luma]format=gray[crown_alpha];"
                "[crown_color][crown_alpha]alphamerge,"
                "format=rgba[crown_rgba];"
                "{prev}[crown_rgba]overlay=format=auto[out]"
            ).format(idx=crown_idx, prev=prev_stage)

        if show_hud and not self._has_drawtext():
            self.log(
                "Burn-ins skipped: this ffmpeg build has no "
                "drawtext filter. The movie has no HUD text.")
        if show_hud and self._has_drawtext():
            hud_chain = self._build_hud_drawtext(
                start_frame, focal_lengths, resolution=resolution,
                plate_name=plate_name, rig_lines=rig_lines)
            filter_complex = filter_complex.replace(
                "[out]", "[pre_hud]")
            filter_complex += ";" + hud_chain

        # Pad to even dimensions for libx264 (no-op if already even).
        if not png_output:
            filter_complex = filter_complex.replace(
                "[out]", "[pre_pad]")
            filter_complex += (
                ";[pre_pad]pad=ceil(iw/2)*2:ceil(ih/2)*2[out]")

        # Write filter_complex to a temp script file to avoid
        # Windows colon-escaping issues with fontfile paths.
        cmd.extend(["-map", "[out]"])

        if png_output:
            # Output as PNG sequence
            out_pattern = os.path.join(
                output_path,
                os.path.basename(output_path) + ".%04d.png")
            cmd.extend([
                "-start_number", start_num,
                out_pattern,
            ])
        else:
            cmd.extend([
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-crf", "18",
                "-preset", "ultrafast",
                "-movflags", "+faststart",
                output_path,
            ])

        self._trace("Compositing passes...")
        try:
            import glob as _glob
            n_frames = len(_glob.glob(os.path.join(
                plate_dir, "{}.*.png".format(plate_base))))
            result = self._run_ffmpeg(
                cmd, filter_complex=filter_complex,
                log_prefix="ffmpeg composite",
                timeout=self._encode_timeout(n_frames))
            if result.returncode != 0:
                sys.stderr.write(
                    "ffmpeg composite failed (exit {}):\n{}\n".format(
                        result.returncode, result.stderr))
                self.log(
                    "Composite encoding failed. See Script Editor.")
                return False
            self._trace("Composite encoding complete.")
            return True
        except subprocess.TimeoutExpired:
            self.log("Composite encoding timed out.")
            return False
        except Exception as e:
            sys.stderr.write(
                "ffmpeg composite exception: {}\n".format(e))
            self.log("Composite encoding error. See Script Editor.")
            return False

    @staticmethod
    def _clear_png_sequence(path_base):
        """Delete <path_base>.*.png left by an earlier render.

        The QC temp folders are fixed per shot and survive a failed run.
        ffmpeg reads an image sequence until the first missing frame, so
        a shorter re-render on top of old frames picked them up as extra
        frames at the end of the movie. Only this sequence's files are
        removed; other files in the folder are left alone.
        """
        import glob as _glob
        pattern = os.path.join(
            _glob.escape(os.path.dirname(path_base)),
            _glob.escape(os.path.basename(path_base)) + ".*.png")
        for f in _glob.glob(pattern):
            try:
                os.remove(f)
            except OSError as exc:
                sys.stderr.write(
                    "{} could not remove stale frame {}: {}\n".format(
                        LOG_PREFIX, f, exc))

    @staticmethod
    def _cleanup_temp_pngs(png_dir):
        """Delete a temporary PNG sequence directory.

        Robust to Windows quirks: clears read-only attributes and
        retries on PermissionError. Logs unrecoverable failures to
        the Script Editor so they don't hide silently.
        """
        if not png_dir or not os.path.isdir(png_dir):
            return

        def _on_rm_error(func, path, exc_info):
            # Common Windows case: file marked read-only or briefly
            # locked. Clear the bit and retry.
            try:
                import stat as _stat
                os.chmod(path, _stat.S_IWRITE | _stat.S_IREAD)
                func(path)
            except Exception:
                pass

        try:
            shutil.rmtree(png_dir, onerror=_on_rm_error)
        except Exception as e:
            sys.stderr.write(
                "{} temp cleanup failed for {}: {}\n".format(
                    LOG_PREFIX, png_dir, e))
            return
        # Verify it's actually gone -- onerror swallows individual
        # file failures. If anything remains, surface it so the
        # artist knows where the leftovers are.
        if os.path.isdir(png_dir):
            try:
                remaining = os.listdir(png_dir)
            except Exception:
                remaining = ["<unreadable>"]
            sys.stderr.write(
                "{} temp dir not fully removed: {} ({} item(s) "
                "remain)\n".format(
                    LOG_PREFIX, png_dir, len(remaining)))

    @staticmethod
    def _is_descendant_of(node, ancestor):
        """Return True if *node* is the same as or a descendant of *ancestor*."""
        if not node or not ancestor:
            return False
        node_long = cmds.ls(node, long=True)
        ancestor_long = cmds.ls(ancestor, long=True)
        if not node_long or not ancestor_long:
            return False
        # A node's long name starts with the ancestor's long name + "|"
        return (node_long[0] == ancestor_long[0]
                or node_long[0].startswith(ancestor_long[0] + "|"))

    @staticmethod
    def _is_in_hidden_display_layer(node, _hidden_members=None):
        """Return True if *node* belongs to a display layer whose
        visibility is turned off.  Checks the node itself and all
        ancestors so that a hidden parent group also hides children.
        """
        if not node or not cmds.objExists(node):
            return False
        long_names = cmds.ls(node, long=True)
        if not long_names:
            return False
        if _hidden_members is None:
            _hidden_members = Exporter._hidden_layer_members()
        ln = long_names[0]
        for member in _hidden_members:
            if ln == member or ln.startswith(member + "|"):
                return True
        return False

    @staticmethod
    def _hidden_layer_members():
        """Long paths of all members of hidden display layers.

        One pass over the scene's display layers, so callers can
        test many nodes by prefix match instead of issuing
        per-ancestor listConnections queries per node.
        """
        hidden = []
        for layer in cmds.ls(type="displayLayer") or []:
            if layer == "defaultLayer":
                continue
            try:
                if cmds.getAttr(layer + ".visibility"):
                    continue
            except Exception:
                continue
            members = cmds.editDisplayLayerMembers(
                layer, query=True, fullNames=True) or []
            hidden.extend(members)
        return hidden

    @staticmethod
    def _filter_hidden_layers(nodes):
        """Remove nodes that belong to a hidden display layer."""
        hidden = Exporter._hidden_layer_members()
        if not hidden:
            return list(nodes)
        return [n for n in nodes
                if not Exporter._is_in_hidden_display_layer(n, hidden)]

    def _delete_thirdparty_plugin_nodes(self):
        """Delete all scene nodes registered by third-party plugins.

        Handles three categories:
        1. Nodes from known third-party renderer plugins (Arnold, V-Ray,
           RenderMan, Redshift, etc.)  -- matched by plugin name.
        2. Nodes from any plugin installed outside Autodesk's install
           folder (the parent of MAYA_LOCATION). Autodesk ships Bifrost
           and Maya USD beside Maya, not inside it; comparing against
           MAYA_LOCATION alone stripped their nodes from every .ma.
        3. Unknown / unknownDag nodes  -- left behind when the originating
           plugin is not loaded on this machine.

        After removing plugin nodes, runs MLdeleteUnused to sweep up
        any shading networks or utility nodes that are now orphaned.
        """
        maya_location = os.environ.get(
            "MAYA_LOCATION",
            os.path.dirname(os.path.dirname(sys.executable)))
        maya_location = os.path.normcase(os.path.normpath(maya_location))
        autodesk_root = os.path.dirname(maya_location) + os.sep

        plugins_in_use = cmds.pluginInfo(
            query=True, pluginsInUse=True) or []
        # pluginsInUse returns [name, version, name, version, …]
        plugin_names = plugins_in_use[::2]

        for plugin in plugin_names:
            is_thirdparty = plugin in _THIRDPARTY_RENDERER_PLUGINS
            if not is_thirdparty:
                try:
                    ppath = cmds.pluginInfo(
                        plugin, query=True, path=True) or ""
                    ppath = os.path.normcase(os.path.normpath(ppath))
                    if not ppath.startswith(autodesk_root):
                        is_thirdparty = True
                except Exception:
                    pass
            if not is_thirdparty:
                continue
            node_types = cmds.pluginInfo(
                plugin, query=True, dependNode=True) or []
            if not node_types:
                continue
            try:
                nodes = cmds.ls(type=node_types) or []
            except Exception:
                nodes = []
                for nt in node_types:
                    nodes.extend(cmds.ls(type=nt) or [])
            self._batch_unlock_delete(nodes)

        # Catch nodes whose plugin is not loaded (shows as unknown).
        self._batch_unlock_delete(
            cmds.ls(type=("unknown", "unknownDag")) or [])

        # Sweep orphaned shading networks / utility nodes.
        try:
            mel.eval("MLdeleteUnused")
        except Exception:
            pass

    @staticmethod
    def _batch_unlock_delete(nodes):
        """Unlock and delete nodes in one batched call, falling back
        to per-node deletion if the batch fails (e.g. a node that
        vanished when a dependent was deleted)."""
        nodes = [n for n in nodes if cmds.objExists(n)]
        if not nodes:
            return
        try:
            cmds.lockNode(nodes, lock=False)
            cmds.delete(nodes)
        except Exception:
            for node in nodes:
                if cmds.objExists(node):
                    try:
                        cmds.lockNode(node, lock=False)
                        cmds.delete(node)
                    except Exception:
                        pass

    @staticmethod
    def _is_locator_only_subtree(node):
        """Return True if `node`'s subtree (itself + all descendants)
        contains at least one shape and every shape is a locator.

        Used to identify tracking-marker transforms / groups that
        must be skipped by the freeze sweep -- artists need the
        markers' world-space positions preserved, and freezing
        would push the parent TRS down into the locator children.
        Empty groups (no shapes anywhere) are NOT treated as
        markers; freezing them is a no-op so they fall through to
        the normal path.
        """
        # allDescendents does NOT combine with the shapes flag -- that
        # pairing returns None whenever the node's own children are
        # transforms, which is exactly the tracker_grp case.  Descend
        # unfiltered and sieve the shapes out with ls instead.
        kids = cmds.listRelatives(
            node, allDescendents=True, fullPath=True) or []
        all_shapes = cmds.ls(kids, shapes=True, long=True) or []
        if not all_shapes:
            return False
        for shp in all_shapes:
            try:
                if cmds.nodeType(shp) != "locator":
                    return False
            except Exception:
                return False
        return True

    @staticmethod
    def _prep_static_geo_for_export(proxy_geos):
        """Delete construction history on each static/proxy geo, then
        freeze its TRS so exports get identity root transforms
        (world-space position is baked into the shape).

        History is deleted first because that is the order the freeze
        wants: a modelling stack left on the node is dead weight in a
        deliverable, and clearing it leaves nothing for makeIdentity to
        push a transformGeometry through.  ``delete -ch`` descends the
        whole subtree, so picking a group cleans everything under it.

        Tracking-marker transforms (those whose subtree contains only
        locator shapes) are skipped entirely so their world-space
        positions survive into the export -- artists rely on them as
        scene-space reference points.

        Caller is responsible for reverting via an undo chunk or
        snapshot restore  -- this function does NOT preserve the
        original scene.  Per-node failures are logged but do not
        abort the sweep.

        Returns the number of nodes successfully frozen.
        """
        count = 0
        for geo in proxy_geos or []:
            if not geo or not cmds.objExists(geo):
                continue
            if Exporter._is_locator_only_subtree(geo):
                sys.stderr.write(
                    LOG_PREFIX + " Skipping freeze on tracking "
                    "marker '{}' (locator-only subtree)\n".format(geo))
                continue
            try:
                cmds.delete(geo, constructionHistory=True)
            except Exception as e:
                sys.stderr.write(
                    LOG_PREFIX + " Delete history failed on "
                    "'{}': {}\n".format(geo, e))
            try:
                cmds.makeIdentity(
                    geo, apply=True, translate=True,
                    rotate=True, scale=True, normal=0,
                    preserveNormals=True)
                count += 1
            except Exception as e:
                sys.stderr.write(
                    LOG_PREFIX + " Freeze transform failed on "
                    "'{}': {}\n".format(geo, e))
        return count

    @staticmethod
    def _isolate_members(panel):
        """Members of *panel*'s isolate-select set ([] if none)."""
        try:
            view_set = cmds.isolateSelect(
                panel, query=True, viewObjects=True)
            if view_set and cmds.objExists(view_set):
                return cmds.sets(view_set, query=True) or []
        except Exception:
            pass
        return []

    @staticmethod
    def _set_isolate_members(panel, members):
        """Make *members* the whole of *panel*'s isolate-select set.

        Used to empty an isolation the artist already had before the QC
        adds its own objects (or their isolated props render in the
        movie), and to put their members back afterwards (or ours stay
        isolated in their viewport).
        """
        try:
            view_set = cmds.isolateSelect(
                panel, query=True, viewObjects=True)
            if not view_set or not cmds.objExists(view_set):
                return
            cmds.sets(clear=view_set)
            keep = [m for m in members or []
                    if cmds.objExists(m.split(".", 1)[0])]
            if keep:
                cmds.sets(keep, add=view_set)
            cmds.isolateSelect(panel, update=True)
        except Exception as exc:
            sys.stderr.write(
                LOG_PREFIX + " isolate select reset failed: {}\n".format(
                    exc))

    @staticmethod
    def _shading_assignments(node):
        """Every shading assignment on *node* (a shape, or a transform
        meaning its shapes) as ``[(shadingEngine, [members])]``.

        Members are what the set actually holds -- the whole shape, or
        face ranges for a per-face assignment -- so
        _restore_shading_assignments puts back exactly what was there.
        Saving only the first shadingEngine and re-assigning the whole
        object to it collapsed per-face materials to one.
        """
        if cmds.ls(node, shapes=True):
            shapes = cmds.ls(node, long=True) or []
        else:
            shapes = cmds.listRelatives(
                node, shapes=True, noIntermediate=True,
                fullPath=True) or []
        saved = []
        for shp in shapes:
            owners = {shp}
            owners.update(cmds.listRelatives(
                shp, parent=True, fullPath=True) or [])
            sgs = []
            for sg in cmds.listConnections(
                    shp, type="shadingEngine") or []:
                if sg not in sgs:
                    sgs.append(sg)
            for sg in sgs:
                members = [
                    m for m in cmds.ls(
                        cmds.sets(sg, query=True) or [], long=True)
                    if m.split(".", 1)[0] in owners]
                if members:
                    saved.append((sg, members))
        return saved

    @staticmethod
    def _restore_shading_assignments(saved):
        """Put back assignments saved by _shading_assignments."""
        for sg, members in saved or []:
            try:
                if cmds.objExists(sg):
                    cmds.sets(members, edit=True, forceElement=sg)
            except Exception:
                pass

    @staticmethod
    def _swap_to_default_shader(roots):
        """Assign every renderable surface under *roots* to Maya's
        default lambert.  Returns ``{shape: saved assignments}`` (see
        _shading_assignments) for the shapes it changed.

        A shading network is what carries paths to the original
        textures into an export, so both the .ma and the .fbx strip it.
        Collected as SHAPES, not meshes: a NURBS surface or subdiv
        otherwise keeps its assignment, and one un-stripped surface
        drags the whole network -- file nodes and their absolute
        texture paths -- back into the exported file, including the
        textures used by meshes that WERE stripped.
        """
        # allDescendents does NOT combine with the shapes flag -- that
        # pairing returns None -- so descend unfiltered and sieve the
        # shapes out with ls.
        surfaces = []
        for node in roots:
            if node and cmds.objExists(node):
                kids = cmds.listRelatives(
                    node, allDescendents=True, fullPath=True) or []
                surfaces.extend(
                    cmds.ls(kids, shapes=True, long=True) or [])
        original = {}
        for shp in surfaces:
            try:
                saved = Exporter._shading_assignments(shp)
            except Exception:
                continue
            # Any non-default material, including one on a few faces,
            # carries its texture paths into the export.
            if any(sg != "initialShadingGroup" for sg, _ in saved):
                original[shp] = saved
        # One batched set edit instead of per-shape edits (each edit
        # dirties the shading graph and is replayed by any undo).
        if original:
            try:
                cmds.sets(list(original), edit=True,
                          forceElement="initialShadingGroup")
            except Exception:
                for shp in original:
                    try:
                        cmds.sets(shp, edit=True,
                                  forceElement="initialShadingGroup")
                    except Exception:
                        pass
        return original

    # Camera-shape attributes that define the lens but are not
    # keyable, so a plain keyable sweep would leave them editable.
    _CAM_LENS_ATTRS = (
        "horizontalFilmOffset",
        "verticalFilmOffset",
        "nearClipPlane",
        "farClipPlane",
    )

    @staticmethod
    def _lock_camera_attrs(camera, keep_clip=False):
        """Lock the camera's keyable attributes plus its lens
        intrinsics.  Returns the number of plugs locked.

        Called just before the .ma is written so the exported camera
        arrives read-only downstream: a solved camera is a measurement,
        and nudging it silently invalidates every element tracked to it.
        Locked attributes still evaluate their anim curves, so playback
        is unaffected.

        Display attributes (film gate overlay, resolution gate, locator
        scale) are deliberately left free  -- they change how the camera
        is drawn, not what it solved to.

        The .ma is the only deliverable that can carry this: FBX,
        Alembic, USD and OBJ have no notion of a locked attribute.
        Plugs already locked in the source scene are left alone so the
        undo that follows the export restores the original state.

        keep_clip leaves the near and far clip free (Bypass Clipping
        Plane Ctrl).
        """
        nodes = [camera]
        nodes.extend(cmds.listRelatives(
            camera, shapes=True, type="camera") or [])
        locked = 0
        for node in nodes:
            attrs = list(cmds.listAttr(node, keyable=True) or [])
            if cmds.nodeType(node) == "camera":
                attrs.extend(Exporter._CAM_LENS_ATTRS)
            for attr in attrs:
                if keep_clip and attr in ("nearClipPlane", "farClipPlane"):
                    continue
                plug = "{}.{}".format(node, attr)
                try:
                    if cmds.getAttr(plug, lock=True):
                        continue
                    cmds.setAttr(plug, lock=True)
                    locked += 1
                except Exception:
                    # Compound parents, missing attrs on odd camera
                    # types -- skip rather than fail the export.
                    pass
        return locked

    def export_ma(self, file_path, camera, geo_roots, rig_roots, proxy_geos,
                  start_frame=None, end_frame=None):
        """Export selection as Maya ASCII.

        Camera should already be renamed to 'cam_main' by the caller.

        Args:
            geo_roots: list of geo root transforms (or empty list).
            rig_roots: list of rig root transforms (or empty list).
            proxy_geos: list of static/proxy geo transforms (or empty list).
            start_frame: If provided, the exported .ma file's playback
                range is set to this start frame (then restored).
            end_frame: If provided, the exported .ma file's playback
                range is set to this end frame (then restored).
        """
        orig_min = orig_max = orig_ast = orig_aet = None
        _ma_cleanup_done = False
        try:
            geo_roots = geo_roots or []
            rig_roots = rig_roots or []
            proxy_geos = proxy_geos or []
            # Skip camera from selection if it's already a descendant
            # of any assigned group  -- it will be exported as part of
            # that hierarchy.
            all_roots = geo_roots + rig_roots + proxy_geos
            cam_under_root = any(
                self._is_descendant_of(camera, gr)
                for gr in all_roots if gr
            )
            effective_cam = None if cam_under_root else camera
            sel = [effective_cam] if effective_cam else []
            sel.extend(proxy_geos)
            sel.extend(geo_roots)
            sel.extend(rig_roots)
            # Include image plane transforms so the source footage
            # reference is preserved in the exported .ma file.
            if camera:
                sel.extend(self._get_image_plane_transforms(camera))
            if not sel:
                self.log("MA skipped  -- nothing to export.")
                return False

            # Temporarily set the scene's playback range so the
            # exported .ma stores the correct frame range.
            if start_frame is not None and end_frame is not None:
                orig_min = cmds.playbackOptions(
                    query=True, minTime=True)
                orig_max = cmds.playbackOptions(
                    query=True, maxTime=True)
                orig_ast = cmds.playbackOptions(
                    query=True, animationStartTime=True)
                orig_aet = cmds.playbackOptions(
                    query=True, animationEndTime=True)
                cmds.playbackOptions(
                    minTime=start_frame, maxTime=end_frame,
                    animationStartTime=start_frame,
                    animationEndTime=end_frame)

            # Everything below (shader swap, unknown-node cleanup,
            # metadata group) is wrapped in a single undo chunk so the
            # entire set of scene modifications is rolled back after
            # the export finishes.
            cmds.undoInfo(openChunk=True)
            _ma_cleanup_done = True

            # Replace all custom shaders with the default lambert so
            # the exported .ma contains only default materials, and no
            # paths to the original textures.  Rolled back with the
            # rest of the undo chunk once the export finishes.
            Exporter._swap_to_default_shader(sel)

            # Set image plane coverage and Maya render resolution to
            # match the actual source image dimensions. Unknown (no
            # image plane, or its file unreadable): leave the scene's
            # own values rather than stamping in 1920x1080.
            plate_res = (self._get_image_plane_resolution(
                camera, default=None) if camera else None)
            if camera and not plate_res:
                self.log("MA: plate resolution unknown; render "
                         "resolution and image plane coverage left "
                         "as they are.")
            if plate_res:
                plate_w, plate_h = plate_res
                cam_shapes = cmds.listRelatives(
                    camera, shapes=True, type="camera") or []
                for shp in cam_shapes:
                    for ip in (cmds.listConnections(
                            "{}.imagePlane".format(shp),
                            type="imagePlane") or []):
                        ip_shapes = cmds.listRelatives(
                            ip, shapes=True,
                            type="imagePlane") or []
                        ip_shape = ip_shapes[0] if ip_shapes else ip
                        try:
                            cmds.setAttr(
                                "{}.coverageX".format(ip_shape),
                                plate_w)
                            cmds.setAttr(
                                "{}.coverageY".format(ip_shape),
                                plate_h)
                            cmds.setAttr(
                                "{}.coverageOriginX".format(
                                    ip_shape), 0)
                            cmds.setAttr(
                                "{}.coverageOriginY".format(
                                    ip_shape), 0)
                        except Exception:
                            pass
                cmds.setAttr("defaultResolution.width", plate_w)
                cmds.setAttr("defaultResolution.height", plate_h)

            # Remove third-party plugin nodes and unknown nodes so
            # the exported .ma is clean (no RenderMan, Arnold, V-Ray,
            # Redshift, etc.).  Covers both loaded and unloaded plugins.
            try:
                self._delete_thirdparty_plugin_nodes()
            except Exception as exc:
                self.log("MA: removing third-party plugin nodes failed. "
                         "See Script Editor.")
                sys.stderr.write(
                    LOG_PREFIX + " Third-party node cleanup failed: "
                    "{}\n".format(exc))

            # Create metadata group with version and export date
            info_grp = cmds.group(em=True, name="ExportGenie_info")
            cmds.addAttr(info_grp, ln="notes", dt="string")
            cmds.setAttr(
                info_grp + ".notes",
                "Export Genie {} | {}".format(
                    TOOL_VERSION,
                    datetime.date.today().isoformat()),
                type="string")
            sel.append(info_grp)

            # Lock the camera down last, after every attribute
            # this export writes has been set.  Rolled back with the
            # rest of the undo chunk, so the live scene is untouched.
            if camera and cmds.objExists(camera):
                n_locked = Exporter._lock_camera_attrs(
                    camera, keep_clip=self.keep_clip)
                self._trace(
                    "MA: locked {} camera attribute(s) on "
                    "'{}'.".format(n_locked, camera))

            cmds.select(sel, replace=True)
            cmds.file(
                file_path,
                exportSelected=True,
                type="mayaAscii",
                force=True,
                preserveReferences=False,
                channels=True,
                expressions=True,
                constraints=True,
                constructionHistory=True,
            )
            return True
        except Exception as e:
            self._log_error("MA", e)
            return False
        finally:
            # Runs on success AND on exceptions raised anywhere after
            # the playback range / undo chunk were set up, so a
            # mid-setup failure can no longer leave the chunk open or
            # the playback range unrestored.
            if orig_min is not None:
                cmds.playbackOptions(
                    minTime=orig_min, maxTime=orig_max,
                    animationStartTime=orig_ast,
                    animationEndTime=orig_aet)
            # Undo all pre-export scene modifications (shader
            # swap, unknown-node cleanup, metadata group).
            if _ma_cleanup_done:
                try:
                    cmds.undoInfo(closeChunk=True)
                    cmds.undo()
                except Exception:
                    pass

    @staticmethod
    def _create_metadata_grp():
        """Create a temporary empty group whose name encodes version + date."""
        name = "ExportGenie_{}_{}".format(
            TOOL_VERSION,
            datetime.date.today().isoformat().replace("-", ""))
        grp = cmds.group(em=True, name=name)
        return grp

    # Camera-shape attributes an artist may animate; any that are driven
    # on the original are baked onto the FBX copy (see _world_baked_camera).
    _FBX_CAMERA_LENS_ATTRS = (
        "focalLength", "horizontalFilmAperture", "verticalFilmAperture",
        "horizontalFilmOffset", "verticalFilmOffset", "lensSqueezeRatio",
        "fStop", "focusDistance", "nearClipPlane", "farClipPlane",
        "cameraScale", "overscan", "postScale", "preScale",
    )

    def _world_baked_camera(self, camera, start_frame, end_frame):
        """Return a standalone, world-space-baked copy of *camera* for the
        FBX export, plus the throwaway nodes to delete afterward.

        Unreal's FBX importer applies its axis conversion and camera-aim
        fix (-Z look -> +X look) directly to the camera; when the camera
        sits under a parent transform those do not compose through the
        parent and the camera lands ~90 deg off in Unreal. A copy that
        carries the full world transform on its own (parentless) channels
        avoids that. The bake is driven by a parent constraint, so it is
        correct no matter how the camera got there -- grouped,
        repositioned, or parented to a moving object -- and it leaves the
        original camera and its hierarchy untouched.

        A camera already at the world root needs no fix, so the original
        is returned with an empty cleanup list.
        """
        if not camera or not cmds.objExists(camera):
            return camera, []
        if not cmds.listRelatives(camera, parent=True, fullPath=True):
            return camera, []

        short = camera.rsplit("|", 1)[-1].rsplit(":", 1)[-1]
        dup = cmds.duplicate(camera, returnRootsOnly=True)[0]
        # Track the copy by UUID: once it carries the original's short
        # name, that name alone is ambiguous.
        dup_uuid = cmds.ls(dup, uuid=True)[0]

        def dup_path():
            return cmds.ls(dup_uuid, long=True)[0]

        try:
            if cmds.listRelatives(dup, parent=True, fullPath=True):
                cmds.parent(dup, world=True)
            # Same short name as the original (e.g. cam_main) so the FBX
            # camera matches the other formats. Maya allows it because
            # the copy sits at the world root and the original does not.
            cmds.rename(dup_path(), short)
            dup = dup_path()

            # The constraint owns placement, so clear the copy's
            # transform channels (unlock + drop any copied animation) and
            # reset scale so nothing fights it.
            for a in ("translate", "rotate", "scale"):
                for ax in "XYZ":
                    attr = "{}.{}{}".format(dup, a, ax)
                    Exporter._unlock_for_bake(attr)
                    try:
                        cmds.cutKey(attr, clear=True)
                    except Exception:
                        pass
            for ax in "XYZ":
                try:
                    cmds.setAttr("{}.scale{}".format(dup, ax), 1.0)
                except Exception:
                    pass

            # cmds.duplicate copies the shape's static values but not its
            # input connections, so an animated lens (zoom, focus pull,
            # film offset) would export frozen. Drive the copy's lens
            # attributes from the original and bake them with the
            # transform.
            bake_plugs = ["{}.{}".format(dup, a) for a in
                          ("tx", "ty", "tz", "rx", "ry", "rz")]
            src_shapes = cmds.listRelatives(
                camera, shapes=True, type="camera", fullPath=True) or []
            dup_shapes = cmds.listRelatives(
                dup, shapes=True, type="camera", fullPath=True) or []
            if src_shapes and dup_shapes:
                for attr in Exporter._FBX_CAMERA_LENS_ATTRS:
                    src_plug = "{}.{}".format(src_shapes[0], attr)
                    if not cmds.listConnections(
                            src_plug, source=True, destination=False):
                        continue
                    dst_plug = "{}.{}".format(dup_shapes[0], attr)
                    Exporter._unlock_for_bake(dst_plug)
                    cmds.connectAttr(src_plug, dst_plug, force=True)
                    bake_plugs.append(dst_plug)

            con = cmds.parentConstraint(camera, dup, maintainOffset=False)
            # Suspend viewport redraws: simulation=True steps every frame
            # and would otherwise redraw the whole viewport per frame.
            cmds.refresh(suspend=True)
            try:
                cmds.bakeResults(
                    bake_plugs, t=(int(start_frame), int(end_frame)),
                    simulation=True, preserveOutsideKeys=False,
                    minimizeRotation=True)
            finally:
                cmds.refresh(suspend=False)
            try:
                cmds.delete(con)
            except Exception:
                pass
        except Exception:
            # Do not leave a half-built copy (and its constraint) behind.
            for node in cmds.ls(dup_uuid, long=True):
                try:
                    cmds.delete(node)
                except Exception:
                    pass
            raise
        sys.stderr.write(
            LOG_PREFIX + " FBX: exporting world-baked camera copy '{}' "
            "in place of parented '{}'.\n".format(dup, camera))
        return dup, [dup]

    def export_fbx(self, file_path, camera, geo_roots, rig_roots, proxy_geos,
                   start_frame, end_frame,
                   export_input_connections=False):
        """Export camera + geo + rig + proxy geo as FBX with baked keyframes.

        UE5-conforming settings: Resample All ON, Tangents ON, Up Axis Z.

        Args:
            geo_roots: list of geo root transforms (or empty list).
            rig_roots: list of rig root transforms (or empty list).
            proxy_geos: list of static/proxy geo transforms (or empty list).
            export_input_connections: If True, the FBX plugin follows
                input connections (deformers, anim curves) from the
                selected nodes.  Required for blendshape weight
                animation export; the plugin must discover the
                blendShape node via the mesh's deformation chain.
        """
        try:
            geo_roots = geo_roots or []
            rig_roots = rig_roots or []
            proxy_geos = proxy_geos or []
            # Ensure FBX plugin is loaded
            if not cmds.pluginInfo("fbxmaya", query=True, loaded=True):
                try:
                    cmds.loadPlugin("fbxmaya")
                except Exception:
                    self.log("FBX plugin not available. See Script Editor.")
                    cmds.confirmDialog(
                        title="FBX Plugin Not Found",
                        message=(
                            "Export Genie {}\n\n"
                            "The FBX plugin (fbxmaya) could not be loaded.\n\n"
                            "To enable it, go to:\n"
                            "Windows > Settings/Preferences > Plug-in Manager\n\n"
                            "Find 'fbxmaya' in the list and check 'Loaded'."
                        ).format(TOOL_VERSION),
                        button=["OK"],
                    )
                    return False

            # Skip camera from selection if it's already a descendant
            # of any assigned group.
            all_roots = geo_roots + rig_roots + proxy_geos
            cam_under_root = any(
                self._is_descendant_of(camera, gr)
                for gr in all_roots if gr
            )
            effective_cam = None if cam_under_root else camera
            sel = [effective_cam] if effective_cam else []
            sel.extend(proxy_geos)
            sel.extend(geo_roots)
            sel.extend(rig_roots)

            # Auto-include deformation skeleton roots that are skin
            # influences on the exported geo but live outside
            # rig_roots (e.g. a separate Joint_GRP group).
            sel_long = set()
            for s in sel:
                if s:
                    sel_long.update(cmds.ls(s, long=True) or [])
            seen_skinclusters = set()
            inf_root_cache = {}
            joints_long = None
            for geo_root in geo_roots:
                if not geo_root or not cmds.objExists(geo_root):
                    continue
                # Find mesh-bearing transforms directly from the
                # descendant mesh shapes instead of probing every
                # transform for shapes.
                mesh_shapes = cmds.listRelatives(
                    geo_root, allDescendents=True, type="mesh",
                    fullPath=True
                ) or []
                mesh_xforms = []
                seen_xforms = set()
                for shp in mesh_shapes:
                    xf = shp.rsplit("|", 1)[0]
                    if xf and xf not in seen_xforms:
                        seen_xforms.add(xf)
                        mesh_xforms.append(xf)
                for desc in mesh_xforms:
                    history = cmds.listHistory(
                        desc, pruneDagObjects=True) or []
                    for h in cmds.ls(
                            history, type="skinCluster") or []:
                        # A skinCluster shared by several meshes only
                        # needs processing once.
                        if h in seen_skinclusters:
                            continue
                        seen_skinclusters.add(h)
                        if joints_long is None:
                            joints_long = set(cmds.ls(
                                type="joint", long=True) or [])
                        influences = cmds.skinCluster(
                            h, query=True, influence=True
                        ) or []
                        # Resolve to long paths
                        influences = [
                            p for i in influences
                            for p in (cmds.ls(i, long=True) or [i])]
                        for inf in influences:
                            # Walk up to the topmost joint.  Long
                            # paths embed the ancestor chain, so test
                            # path prefixes against the joint set
                            # instead of per-step scene queries; all
                            # influences of one skeleton resolve to
                            # the same root, so memoize.
                            current = inf_root_cache.get(inf)
                            if current is None:
                                current = inf
                                parent_path = current.rsplit(
                                    "|", 1)[0]
                                while (parent_path
                                       and parent_path in joints_long):
                                    current = parent_path
                                    parent_path = current.rsplit(
                                        "|", 1)[0]
                                inf_root_cache[inf] = current
                            # Check if already covered by selection
                            long_inf = current
                            covered = any(
                                long_inf.startswith(s + "|")
                                or long_inf == s
                                for s in sel_long)
                            if not covered and current not in sel:
                                # Include the parent group so the
                                # full joint hierarchy is exported
                                parent = cmds.listRelatives(
                                    current, parent=True,
                                    fullPath=True
                                )
                                include = parent[0] if parent else current
                                if include not in sel:
                                    sel.append(include)
                                    sel_long.update(
                                        cmds.ls(include,
                                                long=True) or [])
                                    sys.stderr.write(
                                        LOG_PREFIX + "   Auto-added "
                                        "skin influence root to FBX "
                                        "selection: '{}'\n".format(
                                            include))

            if not sel:
                self.log("FBX skipped  -- nothing to export.")
                return False

            sys.stderr.write(
                LOG_PREFIX + " FBX export selection: {}\n".format(sel))
            sys.stderr.write(
                LOG_PREFIX + "   geo_roots: {}\n".format(geo_roots))
            sys.stderr.write(
                LOG_PREFIX + "   rig_roots: {}\n".format(rig_roots))
            sys.stderr.write(
                LOG_PREFIX + "   proxy_geos: {}\n".format(proxy_geos))
            sys.stderr.write(
                LOG_PREFIX + "   camera: {} (under root: {})\n".format(
                    camera, cam_under_root))
            sys.stderr.write(
                LOG_PREFIX + "   frame range: {} - {}\n".format(
                    start_frame, end_frame))
            sys.stderr.write(
                LOG_PREFIX + "   export_input_connections: "
                "{}\n".format(export_input_connections))

            # Log skinCluster -> dagPose state at export time
            sc_at_export = cmds.ls(type="skinCluster") or []
            dp_at_export = cmds.ls(type="dagPose") or []
            sys.stderr.write(
                LOG_PREFIX + "   skinClusters at export: {}\n".format(
                    sc_at_export))
            sys.stderr.write(
                LOG_PREFIX + "   dagPose nodes at export: {}\n".format(
                    dp_at_export))
            for sc in sc_at_export:
                infs = cmds.skinCluster(
                    sc, query=True, influence=True) or []
                geo = cmds.skinCluster(
                    sc, query=True, geometry=True) or []
                sys.stderr.write(
                    LOG_PREFIX + "     '{}': {} influences, "
                    "geo={}\n".format(sc, len(infs), geo))
            for dp in dp_at_export:
                members = cmds.dagPose(
                    dp, query=True, members=True) or []
                sys.stderr.write(
                    LOG_PREFIX + "     dagPose '{}': {} "
                    "members\n".format(dp, len(members)))

            # Set FBX export options
            mel.eval("FBXResetExport")
            # Include Options
            mel.eval("FBXExportInputConnections -v {}".format(
                "true" if export_input_connections else "false"))
            mel.eval("FBXExportEmbeddedTextures -v false")
            # Animation
            mel.eval("FBXExportQuaternion -v resample")
            # Bake Animation  -- FBX plugin bakes internally without
            # modifying the source scene
            mel.eval("FBXExportBakeComplexAnimation -v true")
            mel.eval(
                "FBXExportBakeComplexStart -v {}".format(int(start_frame))
            )
            mel.eval(
                "FBXExportBakeComplexEnd -v {}".format(int(end_frame))
            )
            mel.eval("FBXExportBakeComplexStep -v 1")
            mel.eval("FBXExportBakeResampleAnimation -v true")
            # Deformed Models
            mel.eval("FBXExportSkins -v true")
            mel.eval("FBXExportShapes -v true")
            # General
            mel.eval("FBXExportSmoothingGroups -v true")
            mel.eval("FBXExportTangents -v true")
            mel.eval("FBXExportSmoothMesh -v false")
            mel.eval("FBXExportConstraints -v false")
            mel.eval("FBXExportCameras -v true")
            mel.eval("FBXExportLights -v false")
            mel.eval("FBXExportSkeletonDefinitions -v true")
            mel.eval("FBXExportInAscii -v false")
            mel.eval('FBXExportFileVersion -v "FBX202000"')
            mel.eval("FBXExportUpAxis z")
            mel.eval("FBXExportConvertUnitString cm")
            mel.eval("FBXExportScaleFactor 1")
            mel.eval("FBXExportUseSceneName -v false")

            # Swap a parented camera for a world-space-baked standalone
            # copy so Unreal's camera-aim conversion doesn't compose
            # through a parent null (see _world_baked_camera). A camera
            # already at the world root is returned unchanged.
            cam_cleanup = []
            if effective_cam and effective_cam in sel:
                fbx_cam, cam_cleanup = self._world_baked_camera(
                    effective_cam, start_frame, end_frame)
                if fbx_cam != effective_cam:
                    sel = [fbx_cam if s == effective_cam else s
                           for s in sel]

            # Create metadata group and include in export
            info_grp = self._create_metadata_grp()
            sel.append(info_grp)

            # Strip custom shaders as the .ma does.  Textures are not
            # embedded (FBXExportEmbeddedTextures is false above), so a
            # surviving material is written into the .fbx as a path
            # reference to the original texture on disk.  Restored in
            # the finally: unlike the .ma path there is no undo chunk
            # around this.
            fbx_orig_shading = Exporter._swap_to_default_shader(sel)

            try:
                cmds.select(sel, replace=True)
                mel_path = file_path.replace("\\", "/").replace('"', '\\"')
                mel.eval('FBXExport -f "{}" -s'.format(mel_path))
            finally:
                for saved in fbx_orig_shading.values():
                    Exporter._restore_shading_assignments(saved)
                if cmds.objExists(info_grp):
                    try:
                        cmds.delete(info_grp)
                    except Exception:
                        pass
                for node in cam_cleanup:
                    if cmds.objExists(node):
                        try:
                            cmds.delete(node)
                        except Exception:
                            pass

            return True
        except Exception as e:
            self._log_error("FBX", e)
            return False

    def export_abc(self, file_path, camera, geo_roots, proxy_geos,
                   start_frame, end_frame, rig_roots=None,
                   strip_namespaces=False):
        """Export camera + geo roots + rig roots + proxy geo as Alembic cache.

        Args:
            geo_roots: list of geo root transforms (or empty list).
            proxy_geos: list of static/proxy geo transforms (or empty list).
            rig_roots: list of rig root transforms (or empty list).
            strip_namespaces: write every node without its namespaces
                (everything left of the last colon). Off by default:
                Matchmove can carry two characters from the same rig,
                whose root names only differ by namespace, and
                AbcExport refuses roots that collide once stripped.
        """
        try:
            geo_roots = geo_roots or []
            proxy_geos = proxy_geos or []
            rig_roots = rig_roots or []
            # Ensure Alembic plugin is loaded
            if not cmds.pluginInfo("AbcExport", query=True, loaded=True):
                try:
                    cmds.loadPlugin("AbcExport")
                except Exception:
                    self.log("ABC plugin not available. See Script Editor.")
                    cmds.confirmDialog(
                        title="Alembic Plugin Not Found",
                        message=(
                            "Export Genie {}\n\n"
                            "The Alembic plugin (AbcExport) could not be loaded.\n\n"
                            "To enable it, go to:\n"
                            "Windows > Settings/Preferences > Plug-in Manager\n\n"
                            "Find 'AbcExport' in the list and check 'Loaded'."
                        ).format(TOOL_VERSION),
                        button=["OK"],
                    )
                    return False

            if not camera and not geo_roots and not proxy_geos and not rig_roots:
                self.log("ABC skipped  -- nothing to export.")
                return False

            # Build root flags  -- camera, geo, static/proxy geo only.
            # Rig roots are excluded  -- ABC needs just the mesh,
            # camera, and any static geo. Only exported roots count
            # here: a camera under a rig root must be a root of its
            # own, or it is left out of the file.
            cam_under_root = any(
                self._is_descendant_of(camera, gr)
                for gr in geo_roots + proxy_geos if gr
            )
            # Create metadata group and include as a root
            info_grp = self._create_metadata_grp()

            # Collect and resolve all root nodes to long paths
            root_candidates = ([camera] + geo_roots
                               + proxy_geos + [info_grp])
            resolved_roots = []
            for node in root_candidates:
                if not node:
                    continue
                if node == camera and cam_under_root:
                    continue
                long_names = cmds.ls(node, long=True)
                if not long_names:
                    if node == info_grp:
                        continue
                    self.log(
                        "ABC failed  -- '{}' not found.".format(node)
                    )
                    return False
                resolved_roots.append(long_names[0])

            # Remove any root that is a descendant of another root
            #  -- AbcExport errors on ancestor/descendant pairs.
            filtered_roots = []
            for root in resolved_roots:
                is_child = False
                for other in resolved_roots:
                    if other == root:
                        continue
                    if root.startswith(other + "|"):
                        is_child = True
                        break
                if not is_child:
                    filtered_roots.append(root)

            root_flags = ""
            for root in filtered_roots:
                root_flags += "-root '{}' ".format(
                    root.replace("'", "\\'"))

            abc_path = file_path.replace("\\", "/")

            job_string = (
                "-frameRange {start} {end} "
                "-uvWrite "
                "-worldSpace "
                "-wholeFrameGeo "
                "{strip}"
                "-dataFormat ogawa "
                "{roots}"
                "-file '{file}'"
            ).format(
                start=int(start_frame),
                end=int(end_frame),
                strip="-stripNamespaces " if strip_namespaces else "",
                roots=root_flags,
                file=abc_path.replace("'", "\\'"),
            )

            sys.stderr.write(
                LOG_PREFIX + " AbcExport job: {}\n".format(
                    job_string))

            try:
                cmds.AbcExport(j=job_string)
            finally:
                if cmds.objExists(info_grp):
                    try:
                        cmds.delete(info_grp)
                    except Exception:
                        pass
            if not os.path.isfile(file_path):
                self.log(
                    "ABC export completed but file not found.")
                sys.stderr.write(
                    LOG_PREFIX + " ABC file missing: "
                    "{}\n".format(file_path))
                return False
            file_size = os.path.getsize(file_path)
            if file_size == 0:
                self.log(
                    "ABC export produced empty file.")
                sys.stderr.write(
                    LOG_PREFIX + " ABC file is 0 bytes: "
                    "{}\n".format(file_path))
                return False
            return True
        except Exception as e:
            self._log_error("ABC", e)
            sys.stderr.write(
                LOG_PREFIX + " ABC exception: {}\n".format(e))
            import traceback
            traceback.print_exc()
            return False

    # --- USD Export ---

    @staticmethod
    def _meshes_under(root_nodes):
        """Deduplicated descendant mesh shapes (long paths) of
        *root_nodes*.  Computed once per export and shared by the
        USD pre-step helpers, which previously each ran their own
        full-descendant sweep over the same roots."""
        meshes = []
        seen = set()
        for root in root_nodes or []:
            if not root or not cmds.objExists(root):
                continue
            for shp in cmds.listRelatives(
                    root, allDescendents=True, type="mesh",
                    fullPath=True) or []:
                if shp not in seen:
                    seen.add(shp)
                    meshes.append(shp)
        return meshes

    def _bypass_postskin_blendshapes(self, root_nodes, meshes=None):
        """Temporarily reroute meshes whose deformer chain ends with a
        blendShape downstream of a skinCluster.

        UsdSkel applies blendshapes in rest space *before* skinning, so
        a Maya chain of `skinCluster -> blendShape -> shape` is not
        representable. mayaUSDExport hits this configuration on the v02
        GenHuman rig (body-morph blendshape) and silently emits the
        skin binding without points/faceVertexCounts/faceVertexIndices.

        Bypassing connects `skinCluster.outputGeometry -> shape.inMesh`
        directly for the duration of the export, so the writer sees a
        plain skinned mesh and writes topology correctly. Restore is
        the caller's responsibility via _restore_postskin_blendshapes.

        Returns a list of (shape, blendshape_out_plug, skin_out_plug)
        tuples describing each rerouting performed.
        """
        bypassed = []
        if meshes is None:
            meshes = self._meshes_under(root_nodes)
        for shp in meshes:
            bs_src = cmds.listConnections(
                shp + ".inMesh", source=True, destination=False,
                plugs=True, type="blendShape") or []
            if not bs_src:
                continue
            bs_plug = bs_src[0]
            bs_node = bs_plug.split(".")[0]
            sc_src = cmds.listConnections(
                bs_node + ".input[0].inputGeometry",
                source=True, destination=False,
                plugs=True, type="skinCluster") or []
            if not sc_src:
                continue
            sc_plug = sc_src[0]
            try:
                cmds.disconnectAttr(bs_plug, shp + ".inMesh")
                cmds.connectAttr(
                    sc_plug, shp + ".inMesh", force=True)
                bypassed.append((shp, bs_plug, sc_plug))
                sys.stderr.write(
                    LOG_PREFIX + " USD bypass post-skin "
                    "blendShape on {}\n".format(shp))
            except Exception as e:
                sys.stderr.write(
                    LOG_PREFIX + " USD bypass failed on "
                    "{}: {}\n".format(shp, e))
        return bypassed

    def _restore_postskin_blendshapes(self, bypassed):
        """Undo _bypass_postskin_blendshapes by reconnecting each
        blendShape output back to its mesh's .inMesh."""
        for shp, bs_plug, sc_plug in bypassed or []:
            try:
                if cmds.isConnected(sc_plug, shp + ".inMesh"):
                    cmds.disconnectAttr(sc_plug, shp + ".inMesh")
                cmds.connectAttr(
                    bs_plug, shp + ".inMesh", force=True)
            except Exception as e:
                sys.stderr.write(
                    LOG_PREFIX + " USD restore failed on "
                    "{}: {}\n".format(shp, e))

    def _plug_is_effectively_static(self, plug, _seen=None, _depth=0,
                                    _cache=None):
        """True if *plug*'s value cannot vary over the frame range:
        either no incoming connection (a plain static value), or an
        upstream driver chain containing no animation / time-dependent
        nodes.

        The GenHuman body-morph weight is *connected* -- to the static
        rig control god_m_godnode_anim.GH_Body_morph (a keyable 1.0,
        no animCurve) -- so the old "any connection => animated" test
        wrongly rejected it, leaving the morph to export as a live
        UsdSkel blendShape (double-morph on round-trip).  Resolving the
        chain lets the freeze path recognise it as the always-on
        correction it is.
        """
        # _cache memoizes final verdicts across sibling weight plugs
        # of one blendShape -- their upstream driver chains are
        # typically shared, so without it the same rig-control
        # network is re-walked per weight.
        if _cache is not None and plug in _cache:
            return _cache[plug]
        if _seen is None:
            _seen = set()
        if plug in _seen:
            return True
        if _depth > 64:
            return False
        _seen.add(plug)
        srcs = cmds.listConnections(
            plug, source=True, destination=False, plugs=True,
            skipConversionNodes=True) or []
        result = True
        for sp in srcs:
            if not self._source_plug_is_static(
                    sp, _seen, _depth + 1, _cache):
                result = False
                break
        if _cache is not None:
            _cache[plug] = result
        return result

    def _source_plug_is_static(self, sp, _seen, _depth, _cache):
        """Helper for _plug_is_effectively_static: True if source plug
        *sp* (the driving end of a connection) cannot vary over time.

        A writable source (a rig control's keyable attribute) holds its
        own value, so only its incoming connection matters. A computed
        output (multiplyDivide.outputX, blendWeighted.output from
        set-driven keys, condition, remapValue...) has no incoming
        connection of its own: its value comes from the node's inputs,
        so all of those are walked. Stopping at the output plug, as
        before, called any utility-driven weight static and froze one
        frame of facial animation into the USD rest pose.
        """
        if _depth > 64:
            return False
        node = sp.split(".", 1)[0]
        ntype = cmds.nodeType(node)
        if (ntype.startswith("animCurve")
                or ntype in ("expression", "time", "motionPath",
                             "pairBlend", "clip", "clipLibrary",
                             "character")):
            return False
        attr = re.sub(r"\[\d+\]", "", sp.split(".", 1)[1]).split(".")[-1]
        try:
            computed = not cmds.attributeQuery(
                attr, node=node, writable=True)
        except Exception:
            computed = True
        if not computed:
            return self._plug_is_effectively_static(
                sp, _seen, _depth, _cache)
        if node in _seen:
            return True
        _seen.add(node)
        upstream = cmds.listConnections(
            node, source=True, destination=False, plugs=True,
            skipConversionNodes=True) or []
        return all(
            self._source_plug_is_static(up, _seen, _depth + 1, _cache)
            for up in upstream)

    def _blendshape_is_static_on(self, bs):
        """True if every weight that drives blendShape *bs* resolves to
        a constant value over the frame range, the envelope is static
        and non-zero, and at least one target weight is non-zero.

        Such a blendShape is an always-on shape correction (e.g. the
        GenHuman body-morph): its deformed output never changes over
        the frame range, so a single baked snapshot is exact.  A
        weight or envelope driven by an animCurve/expression/time --
        directly or through a static rig-control chain -- fails this
        test and is left for the live UsdSkel blendShape path.
        """
        try:
            cache = {}
            env = bs + ".envelope"
            if not self._plug_is_effectively_static(env, _cache=cache):
                return False
            if abs(cmds.getAttr(env)) <= 1e-6:
                return False
            idxs = cmds.getAttr(
                bs + ".weight", multiIndices=True) or []
            if not idxs:
                return False
            any_nonzero = False
            for i in idxs:
                wp = "{}.weight[{}]".format(bs, i)
                if not self._plug_is_effectively_static(
                        wp, _cache=cache):
                    return False
                if abs(cmds.getAttr(wp)) > 1e-6:
                    any_nonzero = True
            return any_nonzero
        except Exception:
            return False

    def _bake_static_preskin_blendshapes(self, root_nodes, meshes=None):
        """Freeze always-on blendshapes that sit *upstream* of a
        skinCluster into the skin's input geometry, for the duration of
        the export.

        UsdSkel can represent a pre-skin blendShape, but mayaUSDExport
        collapses a *sculpted delta* target (`.ipt`/`.ict`) whose weight
        is statically on -- it writes the rest mesh and a zero-offset
        blendShape, so the re-imported character loses the morph and
        comes back as the un-morphed base.  (The GenHuman body-morph
        `GH_Body_morph` is exactly this: a static 1.0 driving a 3213-pt
        sculpted target.)

        Because such a morph never animates, its deformed output is
        constant.  We snapshot that output once and splice the frozen
        mesh in where the blendShape fed its consumer, so the exporter
        sees a plain skinned mesh whose rest pose already includes the
        morph.  No blendShape is written; the silhouette is correct.

        Detection is generic -- a blendShape in a non-intermediate
        deforming mesh's history, upstream of that mesh's skinCluster,
        passing _blendshape_is_static_on -- so it survives rig
        revisions and never hardcodes node names.  Ambiguous topology
        (a blendShape output feeding more than one geometry consumer)
        is skipped rather than risk mis-rewiring the rig.

        Returns a list of (frozen_xform, frozen_shape, src_plug,
        dst_plug) tuples for _restore_baked_preskin_blendshapes.
        """
        baked = []
        seen_bs = set()
        if meshes is None:
            meshes = self._meshes_under(root_nodes)
        for shp in meshes:
            try:
                if cmds.getAttr(shp + ".intermediateObject"):
                    continue
            except Exception:
                continue
            # This mesh's own deformer chain, input -> output. Plain
            # listHistory also walks into other meshes (a joint riveted
            # to another mesh pulls that mesh's blendShapes in), and
            # splicing this mesh's points into their consumer would be
            # wrong.
            try:
                chain = cmds.deformableShape(shp, chain=True) or []
            except Exception:
                chain = []
            skins = [n for n in chain
                     if cmds.nodeType(n) == "skinCluster"]
            if not skins:
                continue
            sc = skins[0]
            sc_idx = chain.index(sc)
            for bs in chain[:sc_idx]:
                if cmds.nodeType(bs) != "blendShape":
                    continue
                if bs in seen_bs:
                    continue
                seen_bs.add(bs)
                if not self._blendshape_is_static_on(bs):
                    continue
                conns = cmds.listConnections(
                    bs + ".outputGeometry", source=False,
                    destination=True, plugs=True,
                    connections=True) or []
                # connections=True -> [srcPlug, dstPlug, ...]
                pairs = [(conns[k], conns[k + 1])
                         for k in range(0, len(conns), 2)]
                if len(pairs) != 1:
                    sys.stderr.write(
                        LOG_PREFIX + " USD bake skipped "
                        "(ambiguous outputs) on {}\n".format(bs))
                    continue
                src_plug, dst_plug = pairs[0]
                # Deformers between the blendShape and the skin stay live
                # after the splice, so they are switched off for the
                # snapshot; otherwise they would apply twice.
                between = chain[chain.index(bs) + 1:sc_idx]
                frozen = None
                sc_env = None
                sc_env_prev = None
                between_prev = []
                try:
                    shp_xform = cmds.listRelatives(
                        shp, parent=True, fullPath=True)[0]
                    # Snapshot the morphed-but-not-skinned shape by
                    # the proven freeze idiom (see export_obj):
                    # zero the skinCluster so the live shape shows
                    # exactly the blendShape output, duplicate the
                    # transform, then delete construction history
                    # to bake the current points into a plain
                    # static mesh.  This is reliable across Maya
                    # versions, unlike duplicating a mesh fed only
                    # by a live .inMesh connection.
                    sc_env = sc + ".envelope"
                    sc_env_prev = cmds.getAttr(sc_env)
                    for node in between:
                        plug = node + ".envelope"
                        if cmds.objExists(plug):
                            between_prev.append(
                                (plug, cmds.getAttr(plug)))
                            cmds.setAttr(plug, 0)
                    cmds.setAttr(sc_env, 0)
                    cmds.refresh(force=True)
                    frozen = cmds.duplicate(
                        shp_xform, name="_eg_bsbaked#",
                        returnRootsOnly=True)[0]
                    cmds.setAttr(sc_env, sc_env_prev)
                    sc_env = None
                    for plug, prev in between_prev:
                        cmds.setAttr(plug, prev)
                    between_prev = []
                    # Strip the duplicated deformer chain -> a
                    # static mesh holding the morphed base.
                    cmds.delete(frozen, constructionHistory=True)
                    try:
                        cmds.parent(frozen, world=True)
                    except Exception:
                        pass
                    frozen_s = cmds.listRelatives(
                        frozen, shapes=True, noIntermediate=True,
                        fullPath=True)[0]
                    cmds.disconnectAttr(src_plug, dst_plug)
                    cmds.connectAttr(
                        frozen_s + ".outMesh", dst_plug,
                        force=True)
                    baked.append(
                        (frozen, frozen_s, src_plug, dst_plug))
                    sys.stderr.write(
                        LOG_PREFIX + " USD bake static pre-skin "
                        "blendShape {}\n".format(bs))
                except Exception as e:
                    sys.stderr.write(
                        LOG_PREFIX + " USD bake failed on "
                        "{}: {}\n".format(bs, e))
                    try:
                        if sc_env is not None \
                                and sc_env_prev is not None:
                            cmds.setAttr(sc_env, sc_env_prev)
                    except Exception:
                        pass
                    for plug, prev in between_prev:
                        try:
                            cmds.setAttr(plug, prev)
                        except Exception:
                            pass
                    try:
                        if frozen and cmds.objExists(frozen):
                            cmds.delete(frozen)
                    except Exception:
                        pass
        return baked

    def _restore_baked_preskin_blendshapes(self, baked):
        """Undo _bake_static_preskin_blendshapes: reconnect each
        blendShape output to its original consumer and delete the
        frozen snapshot."""
        for frozen, frozen_s, src_plug, dst_plug in baked or []:
            try:
                if cmds.isConnected(frozen_s + ".outMesh", dst_plug):
                    cmds.disconnectAttr(
                        frozen_s + ".outMesh", dst_plug)
                cmds.connectAttr(src_plug, dst_plug, force=True)
            except Exception as e:
                sys.stderr.write(
                    LOG_PREFIX + " USD bake-restore reconnect "
                    "failed on {}: {}\n".format(dst_plug, e))
            try:
                if frozen and cmds.objExists(frozen):
                    cmds.delete(frozen)
            except Exception as e:
                sys.stderr.write(
                    LOG_PREFIX + " USD bake-restore cleanup "
                    "failed on {}: {}\n".format(frozen, e))

    def _is_deforming_mesh(self, shp):
        """True if the mesh shape has a skinCluster or blendShape in
        its deformation history (i.e. its points move at runtime)."""
        try:
            hist = cmds.listHistory(
                shp, pruneDagObjects=True, interestLevel=2) or []
        except Exception:
            hist = cmds.listHistory(shp) or []
        return bool(cmds.ls(hist, type=("skinCluster", "blendShape")))

    def _disable_deforming_mesh_normals(self, root_nodes, meshes=None):
        """Stop mayaUSDExport from baking frozen normals on deforming
        meshes.

        With defaultMeshScheme="none" the exporter writes the mesh's
        normals as faceVarying, sampled once at the export pose. For a
        skinned / blendshaped mesh UsdSkel skins the points but not
        those normals, so on re-import they come back as *locked*
        explicit normals that no longer follow the deformation -- the
        character shades as if frozen in the rest pose and all hard
        edges collapse to soft. (This is the studio standard human
        mesh, so the rig mesh hits this on every shot.)

        Setting USD_EmitNormals=0 on each deforming shape makes the
        exporter omit normals entirely; the consuming import then
        recomputes them from the deformed geometry every frame, which
        is correct. Detection is by deformer history only -- no rig /
        mesh names -- so it survives rig revisions.

        Static / proxy geo is left untouched: with no deformation its
        baked normals (and hard edges) round-trip fine and are worth
        keeping.

        Returns a list of (shape, existed, prev_value) tuples for
        _restore_deforming_mesh_normals.
        """
        ATTR = "USD_EmitNormals"
        saved = []
        if meshes is None:
            meshes = self._meshes_under(root_nodes)
        for shp in meshes:
            if cmds.getAttr(shp + ".intermediateObject"):
                continue
            if not self._is_deforming_mesh(shp):
                continue
            attr = shp + "." + ATTR
            try:
                existed = cmds.attributeQuery(
                    ATTR, node=shp, exists=True)
                prev = cmds.getAttr(attr) if existed else None
                if not existed:
                    cmds.addAttr(
                        shp, longName=ATTR,
                        attributeType="bool",
                        minValue=0, maxValue=1)
                cmds.setAttr(attr, 0)
                saved.append((shp, existed, prev))
                sys.stderr.write(
                    LOG_PREFIX + " USD suppress baked normals "
                    "on deforming mesh {}\n".format(shp))
            except Exception as e:
                sys.stderr.write(
                    LOG_PREFIX + " USD normal-suppress failed "
                    "on {}: {}\n".format(shp, e))
        return saved

    def _restore_deforming_mesh_normals(self, saved):
        """Undo _disable_deforming_mesh_normals: delete the attribute
        if we added it, otherwise restore its previous value."""
        ATTR = "USD_EmitNormals"
        for shp, existed, prev in saved or []:
            attr = shp + "." + ATTR
            try:
                if not cmds.objExists(shp):
                    continue
                if existed:
                    cmds.setAttr(attr, prev)
                elif cmds.attributeQuery(ATTR, node=shp, exists=True):
                    cmds.deleteAttr(attr)
            except Exception as e:
                sys.stderr.write(
                    LOG_PREFIX + " USD normal-restore failed on "
                    "{}: {}\n".format(shp, e))

    def export_usd(self, file_path, camera, geo_roots, proxy_geos,
                   start_frame, end_frame, rig_roots=None):
        """Export camera + geo roots + rig roots + proxy geo as USD.

        Args:
            geo_roots: list of geo root transforms (or empty list).
            proxy_geos: list of static/proxy geo transforms (or empty list).
            rig_roots: list of rig root transforms (or empty list).
        """
        try:
            geo_roots = geo_roots or []
            proxy_geos = proxy_geos or []
            rig_roots = rig_roots or []
            # Ensure mayaUsdPlugin is loaded
            try:
                is_loaded = cmds.pluginInfo(
                    "mayaUsdPlugin", query=True, loaded=True)
            except Exception:
                is_loaded = False
            if not is_loaded:
                try:
                    cmds.loadPlugin("mayaUsdPlugin")
                except Exception:
                    self.log("USD plugin not available. See Script Editor.")
                    cmds.confirmDialog(
                        title="USD Plugin Not Found",
                        message=(
                            "Export Genie {}\n\n"
                            "The USD plugin (mayaUsdPlugin) could not be "
                            "loaded.\n\n"
                            "To enable it, go to:\n"
                            "Windows > Settings/Preferences > Plug-in "
                            "Manager\n\n"
                            "Find 'mayaUsdPlugin' in the list and check "
                            "'Loaded'."
                        ).format(TOOL_VERSION),
                        button=["OK"],
                    )
                    return False

            if not camera and not geo_roots and not proxy_geos \
                    and not rig_roots:
                self.log("USD skipped  -- nothing to export.")
                return False

            # Build selection list  -- camera, geo, rig, proxy
            all_roots = geo_roots + proxy_geos
            if rig_roots:
                all_roots = all_roots + rig_roots
            cam_under_root = any(
                self._is_descendant_of(camera, gr)
                for gr in all_roots if gr
            )

            info_grp = None
            usd_wrapper = None
            bypassed_blendshapes = None
            baked_blendshapes = None
            suppressed_normals = None
            try:
                info_grp = self._create_metadata_grp()

                select_nodes = []
                if camera and not cam_under_root:
                    select_nodes.append(camera)
                select_nodes.extend(geo_roots)
                select_nodes.extend(rig_roots)
                select_nodes.extend(proxy_geos)
                select_nodes.append(info_grp)

                # Filter out empty / missing nodes
                select_nodes = [
                    n for n in select_nodes
                    if n and cmds.objExists(n)]

                # USD requires skinned meshes / skeletons to live under a
                # SkelRoot.  If any geo root with blendshapes sits at the
                # scene root (no parent transform), group the world-level
                # nodes under a temp wrapper so the exporter can promote it.
                # Only world-level nodes are wrapped: moving them under an
                # identity group at the world root changes nothing in world
                # space, and ungrouping puts them straight back. Nodes that
                # have a parent stay where they are (the exporter writes
                # them at the stage root with their world transform).
                world_nodes = [
                    n for n in select_nodes
                    if not cmds.listRelatives(n, parent=True, fullPath=True)]
                needs_wrapper = False
                for node in world_nodes:
                    shapes = cmds.listRelatives(
                        node, shapes=True, type="mesh",
                        fullPath=True) or []
                    if any(cmds.listConnections(shp, type="blendShape")
                           for shp in shapes):
                        needs_wrapper = True
                        break
                if needs_wrapper:
                    usd_wrapper = cmds.ls(cmds.group(
                        world_nodes, name="USD_SkelRoot_GRP", world=True),
                        long=True)[0]
                    select_nodes = [usd_wrapper] + [
                        n for n in select_nodes if n not in world_nodes]

                cmds.select(select_nodes, replace=True)

                usd_path = file_path.replace("\\", "/")

                sys.stderr.write(
                    LOG_PREFIX + " USD export: {}\n".format(usd_path))

                # Bypass any blendShape sitting downstream of a skinCluster
                # before computing has_blendshapes -- UsdSkel can't
                # represent post-skin blendshapes (v02 GenHuman rig's
                # body-morph F_BLN), and mayaUSDExport silently drops
                # topology when it sees that chain.
                # One descendant-mesh sweep shared by all pre-steps below.
                usd_meshes = self._meshes_under(select_nodes)

                bypassed_blendshapes = self._bypass_postskin_blendshapes(
                    select_nodes, meshes=usd_meshes)

                # Bake always-on pre-skin blendshapes (e.g. the GenHuman
                # body-morph) into the skin's input geometry.  mayaUSDExport
                # collapses a statically-on sculpted delta target to a
                # zero-offset blendShape, so the morph is lost and the
                # character re-imports as the un-morphed base.  Freezing it
                # in -- before has_blendshapes is computed, so the now
                # disconnected blendShape is not counted -- makes the
                # exporter see a plain skinned mesh whose rest pose already
                # carries the morph.  See _bake_static_preskin_blendshapes.
                baked_blendshapes = self._bake_static_preskin_blendshapes(
                    select_nodes, meshes=usd_meshes)

                # Suppress baked normals on deforming meshes -- otherwise
                # the exporter freezes rest-pose faceVarying normals that
                # UsdSkel never deforms, and the re-imported character
                # shades as if locked in bind pose. See
                # _disable_deforming_mesh_normals.
                suppressed_normals = self._disable_deforming_mesh_normals(
                    select_nodes, meshes=usd_meshes)

                # Only request blendshape export when there are
                # actual blendShape nodes in the selection  -- avoids
                # thousands of harmless but noisy USD plugin warnings.
                has_blendshapes = False
                for m in usd_meshes:
                    if cmds.listConnections(m, type="blendShape"):
                        has_blendshapes = True
                        break

                # Note: mayaUSDExport has no worldspace flag  --
                # transforms are exported in local/hierarchy space.
                # Selected nodes whose parents are outside the
                # selection appear at the USD stage root with their
                # world-space transform baked by the exporter.
                #
                # Re-assert the export selection: the pre-steps above
                # (bypass / bake / normal-suppress) can run
                # cmds.duplicate / parent / delete, each of which
                # mutates the active selection.  mayaUSDExport reads
                # selection=True, so without this the export would
                # silently omit the rig / camera.
                cmds.select(select_nodes, replace=True)
                cmds.mayaUSDExport(
                    file=usd_path,
                    selection=True,
                    frameRange=(int(start_frame), int(end_frame)),
                    frameStride=1.0,
                    defaultMeshScheme="none",
                    # No materials: the default shadingMode writes a
                    # UsdUVTexture carrying the absolute path to the
                    # original texture on disk.
                    shadingMode="none",
                    exportSkels="auto",
                    exportSkin="auto",
                    exportBlendShapes=has_blendshapes,
                    exportVisibility=True,
                    eulerFilter=True,
                    filterTypes=["nurbsCurve"],
                )
            finally:
                self._restore_deforming_mesh_normals(
                    suppressed_normals)
                self._restore_baked_preskin_blendshapes(
                    baked_blendshapes)
                self._restore_postskin_blendshapes(
                    bypassed_blendshapes)
                # ungroup, never delete: deleting the wrapper would take
                # the camera, rig and geo inside it with it.
                if usd_wrapper and cmds.objExists(usd_wrapper):
                    try:
                        cmds.ungroup(usd_wrapper)
                    except Exception as exc:
                        self.log(
                            "USD: could not remove temp group {}: {}"
                            .format(usd_wrapper, exc))
                if info_grp and cmds.objExists(info_grp):
                    try:
                        cmds.delete(info_grp)
                    except Exception:
                        pass
            if not os.path.isfile(file_path):
                self.log(
                    "USD export completed but file not found.")
                sys.stderr.write(
                    LOG_PREFIX + " USD file missing: "
                    "{}\n".format(file_path))
                return False
            file_size = os.path.getsize(file_path)
            if file_size == 0:
                self.log(
                    "USD export produced empty file.")
                sys.stderr.write(
                    LOG_PREFIX + " USD file is 0 bytes: "
                    "{}\n".format(file_path))
                return False
            return True
        except Exception as e:
            self._log_error("USD", e)
            sys.stderr.write(
                LOG_PREFIX + " USD exception: {}\n".format(e))
            import traceback
            traceback.print_exc()
            return False

    # --- OBJ Export ---

    def export_obj(self, file_path, geo_node):
        """Export a single Maya object as OBJ in local space.

        Maya's OBJ exporter writes vertices in world space.  To avoid a
        double-offset in After Effects (where the JSX also sets position/
        rotation/scale), we duplicate the node, zero its transforms, and
        export the duplicate so vertices are written in local space.
        The original is never touched; the duplicate has no incoming
        connections and its channels are unlocked before the reset, and
        it is deleted even when the export fails.

        Args:
            file_path: Output .obj path.
            geo_node: Maya transform node to export.

        Returns:
            bool: True on success.
        """
        try:
            if not cmds.pluginInfo("objExport", query=True, loaded=True):
                cmds.loadPlugin("objExport")

            # Duplicate the geo and zero its transforms so the OBJ
            # exporter writes vertices in local space.  The copy drops
            # constraint/Alembic connections; its channels are
            # unlocked so a locked original can still be reset.
            dup = None
            try:
                dup = cmds.duplicate(
                    geo_node, rr=True, name="_obj_tmp_")[0]
                # Tracked by UUID: reparenting renames its path.
                dup_uuid = cmds.ls(dup, uuid=True)[0]
                cmds.delete(dup, ch=True)
                try:
                    cmds.parent(dup, world=True)
                except Exception:
                    pass  # already at world
                dup = cmds.ls(dup_uuid, long=True)[0]
                for attr in ("t", "r", "s", "tx", "ty", "tz",
                             "rx", "ry", "rz", "sx", "sy", "sz"):
                    cmds.setAttr("{}.{}".format(dup, attr), lock=False)
                identity = [1, 0, 0, 0,
                            0, 1, 0, 0,
                            0, 0, 1, 0,
                            0, 0, 0, 1]
                cmds.xform(dup, worldSpace=True, matrix=identity)

                cmds.select(dup, replace=True)
                cmds.file(
                    file_path,
                    exportSelected=True,
                    type="OBJexport",
                    force=True,
                    options="groups=1;ptgroups=1;materials=0;smoothing=1;normals=1",
                )
            finally:
                if dup and cmds.objExists(dup):
                    cmds.delete(dup)

            return True
        except Exception as e:
            self._log_error("OBJ", e)
            return False

    @staticmethod
    def _is_simple_plane(node):
        """Return True if *node* is a flat/planar mesh (suitable for AE solid).

        Checks whether the world-space bounding box is effectively flat
        along one axis (thinnest extent < 0.1 % of the largest).  This
        catches simple quads as well as subdivided planes.
        """
        shapes = cmds.listRelatives(node, shapes=True, type="mesh") or []
        if not shapes:
            return False
        try:
            bbox = cmds.exactWorldBoundingBox(node)
            extents = [bbox[3] - bbox[0],
                       bbox[4] - bbox[1],
                       bbox[5] - bbox[2]]
            max_ext = max(extents)
            if max_ext < 1e-9:
                return False
            min_ext = min(extents)
            return min_ext / max_ext < 0.001
        except Exception:
            return False

    # --- Face Track: BlendShape conversion helpers ---

    @staticmethod
    def _unique_name(base):
        """Return a unique Maya node name based on *base*."""
        if not cmds.objExists(base):
            return base
        i = 1
        while cmds.objExists("{}{}".format(base, i)):
            i += 1
        return "{}{}".format(base, i)

    @staticmethod
    def _bake_local_trs(src, tgt, start, end):
        """Bake TRS onto *tgt* to match *src* via constraints, then remove them."""
        Exporter._unlock_for_bake(
            ["{}.{}".format(tgt, a)
             for a in ("tx", "ty", "tz", "rx", "ry", "rz",
                       "sx", "sy", "sz")])

        pc = cmds.parentConstraint(src, tgt, mo=True)[0]
        sc = None
        try:
            sc = cmds.scaleConstraint(src, tgt, mo=True)[0]
        except Exception:
            sc = None

        cmds.bakeResults(
            tgt,
            t=(start, end),
            at=["tx", "ty", "tz", "rx", "ry", "rz", "sx", "sy", "sz"],
            simulation=True,
            preserveOutsideKeys=True,
        )

        cmds.delete(pc)
        if sc:
            cmds.delete(sc)

    def convert_abc_to_blendshape(self, src_xform, start_frame, end_frame,
                                   targets_group_name="BS_Targets_GRP",
                                   blendshape_suffix="_BS",
                                   base_suffix="_BSBase"):
        """Convert Alembic per-vertex animation to FBX-ready blendShapes.

        Two-pass approach: creates all targets first, then keys all
        weights.  After keying, target shapes, the targets group, and
        the original source mesh are deleted  -- the blendShape node
        stores deltas internally, so only the base mesh is needed for
        FBX export.  Caller should wrap in an undo chunk to restore
        the scene afterward.

        Returns:
            dict with keys: base_mesh, blendshape_node
        """
        start = int(start_frame)
        end = int(end_frame)
        frames = list(range(start, end + 1))

        original_time = cmds.currentTime(q=True)
        # Viewport redraws add 50-300 ms per frame on heavy
        # scenes; suspend them for the whole conversion (DG
        # evaluation is unaffected).
        cmds.refresh(suspend=True)
        try:
            # Strip namespace and DAG path for clean naming
            short_name = src_xform.split("|")[-1].rsplit(":", 1)[-1]

            self._trace("Creating blendshapes for '{}'  -- {} frames...".format(
                short_name, len(frames)))

            # Preserve hierarchy: parent base under same parent as source
            src_parent = (cmds.listRelatives(
                src_xform, parent=True, fullPath=True) or [None])[0]

            # Create base mesh at start frame
            cmds.currentTime(start, e=True)
            base_name = self._unique_name(short_name + base_suffix)
            base_mesh = cmds.duplicate(src_xform, rr=True, name=base_name)[0]
            cmds.delete(base_mesh, ch=True)

            # Re-parent only if the duplicate ended up under a different parent
            if src_parent:
                base_parent = (cmds.listRelatives(
                    base_mesh, parent=True, fullPath=True) or [None])[0]
                if base_parent != src_parent:
                    try:
                        cmds.parent(base_mesh, src_parent)
                    except Exception as exc:
                        sys.stderr.write(
                            LOG_PREFIX + " Could not parent base "
                            "under {}: {}\n".format(
                                src_parent, exc))

            # (The duplicate already carries the source's rotate order
            # and pivots.)
            self._bake_local_trs(src_xform, base_mesh, start, end)

            # Create blendShape node on the base mesh
            bs_name = self._unique_name(short_name + blendshape_suffix)
            bs_node = cmds.blendShape(
                base_mesh, name=bs_name, origin="local")[0]

            # Targets group (hidden)
            grp_name = self._unique_name(targets_group_name)
            grp = cmds.group(em=True, name=grp_name)
            try:
                cmds.setAttr(grp + ".visibility", 0)
            except Exception:
                pass

            # --- Pass 1: create all targets and add to blendShape ---
            for i, f in enumerate(frames):
                cmds.currentTime(f, e=True)

                tgt_name = self._unique_name(
                    "{}_f{:04d}".format(short_name, f))
                tgt = cmds.duplicate(src_xform, rr=True, name=tgt_name)[0]
                cmds.delete(tgt, ch=True)

                try:
                    cmds.parent(tgt, grp)
                except Exception:
                    pass

                cmds.blendShape(
                    bs_node, e=True, t=(base_mesh, i, tgt, 1.0))

                if (i + 1) % 50 == 0 or (i + 1) == len(frames):
                    self._trace("  {}/{} targets created...".format(
                        i + 1, len(frames)))

            # --- Pass 2: key all weights by index ---
            # Use weight[i] indexing (guaranteed creation order) instead of
            # alias names (which may be reordered or mangled by _unique_name
            # collisions).
            for i, f in enumerate(frames):
                w = "{}.weight[{}]".format(bs_node, i)

                if f > start:
                    cmds.setKeyframe(w, t=f - 1, v=0.0)
                cmds.setKeyframe(w, t=f, v=1.0)

                # Step tangent on the peak key
                try:
                    cmds.keyTangent(
                        w, time=(f, f), itt="stepnext", ott="step")
                except Exception:
                    pass

                # Decay key at f+1 only if within the export range
                if f < end:
                    cmds.setKeyframe(w, t=f + 1, v=0.0)
                    try:
                        cmds.keyTangent(
                            w, time=(f + 1, f + 1),
                            itt="stepnext", ott="step")
                    except Exception:
                        pass

            # Diagnostic: verify keyframes were set
            keyed_count = 0
            for i in range(len(frames)):
                w = "{}.weight[{}]".format(bs_node, i)
                kc = cmds.keyframe(w, query=True, keyframeCount=True) or 0
                if kc > 0:
                    keyed_count += 1
            self._trace("Keyed {}/{} blendshape weights on '{}'.".format(
                keyed_count, len(frames), bs_node))

            # Delete target shapes and their group  -- the blendShape node
            # stores deltas internally, so the physical targets are no
            # longer needed.  Keeping them causes FBX InputConnections to
            # pull them into the export as extra geometry (visible in
            # other DCCs even though hidden in Maya).
            if cmds.objExists(grp):
                try:
                    cmds.delete(grp)
                except Exception as exc:
                    sys.stderr.write(
                        LOG_PREFIX + " WARNING: Could not delete targets "
                        "group '{}': {}\n".format(grp, exc))

            # Delete original Alembic source mesh  -- prevents the FBX
            # exporter from including the original (still Alembic-driven)
            # mesh via InputConnections (visual glitching / double geo).
            if cmds.objExists(src_xform):
                try:
                    cmds.delete(src_xform)
                except Exception as exc:
                    sys.stderr.write(
                        LOG_PREFIX + " WARNING: Could not delete source "
                        "mesh '{}': {}\n".format(src_xform, exc))

            self._trace("Prepared {} target(s) for FBX export.".format(
                len(frames)))
        finally:
            cmds.refresh(suspend=False)
            # Restore original time
            cmds.currentTime(original_time, e=True)

        self._trace("Blendshape conversion complete.")
        return {
            "base_mesh": base_mesh,
            "blendshape_node": bs_node,
        }

    # --- Face Track: classification helpers ---

    @staticmethod
    def _has_driven_transforms(transform):
        """Return True if any TRS channel has an incoming connection.

        Catches AlembicNode, animCurve, expression, constraint, or any
        other driver on translate/rotate/scale channels.
        """
        for attr in ("translateX", "translateY", "translateZ",
                     "rotateX", "rotateY", "rotateZ",
                     "scaleX", "scaleY", "scaleZ"):
            try:
                conns = cmds.listConnections(
                    "{}.{}".format(transform, attr),
                    source=True, destination=False
                ) or []
                if conns:
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _unlock_for_bake(plugs, log_fn=None):
        """Unlock *plugs* so ``cmds.bakeResults`` can write to them.

        The unlock and the channel-box flags go in SEPARATE setAttr calls
        on purpose. Maya refuses to change the *keyable* state of an
        attribute that came from a referenced file, and it rejects the
        whole call when it refuses -- so the combined
        ``setAttr(plug, lock=False, keyable=True, channelBox=True)`` this
        replaces left a referenced-and-locked channel still locked. The
        bake then wrote nothing to it and the export shipped a camera (or
        rig) frozen at a single pose, with the error swallowed. Unlocking
        on its own succeeds on a referenced attribute; the display flags
        are cosmetic and stay best effort.

        Anything still locked afterwards is reported rather than
        swallowed -- a silently static camera in a delivered file is far
        worse than a noisy export. Returns those plugs.
        """
        if isinstance(plugs, str):
            plugs = [plugs]
        stuck = []
        for plug in plugs:
            try:
                cmds.setAttr(plug, lock=False)
            except Exception:
                pass
            try:
                cmds.setAttr(plug, keyable=True, channelBox=True)
            except Exception:
                pass
            try:
                if cmds.getAttr(plug, lock=True):
                    stuck.append(plug)
            except Exception:
                pass
        if stuck:
            shown = ", ".join(p.rsplit("|", 1)[-1] for p in stuck[:6])
            if len(stuck) > 6:
                shown += ", ... (+{} more)".format(len(stuck) - 6)
            sys.stderr.write(
                LOG_PREFIX + " Could not unlock before baking: {}\n".format(
                    shown))
            if log_fn:
                log_fn(
                    "WARNING: {} channel(s) could not be unlocked for "
                    "baking, so the export will hold a STATIC pose for "
                    "them. See Script Editor.".format(len(stuck)))
        return stuck

    @staticmethod
    def _bake_transform_curves(transforms, start, end, log_fn=None):
        """Bake TRS channels in-place via one cmds.bakeResults call.

        Accepts a single transform or a list of transforms.
        simulation=True steps the whole timeline once per call, so
        batching every node into one call collapses N full timeline
        playthroughs into one.

        Replaces driving connections (expressions, constraints, anim layers)
        with simple keyframe curves. Only bakes the individual transforms,
        not their parents or children.  After baking, any non-animCurve
        upstream connections (e.g. AlembicNode) are explicitly disconnected
        so the FBX exporter won't discover and re-export them.
        """
        if isinstance(transforms, str):
            transforms = [transforms]
        transforms = [t for t in transforms
                      if t and cmds.objExists(t)]
        if not transforms:
            return
        trs = ["tx", "ty", "tz", "rx", "ry", "rz", "sx", "sy", "sz"]
        Exporter._unlock_for_bake(
            ["{}.{}".format(t, a) for t in transforms for a in trs],
            log_fn=log_fn)
        cmds.refresh(suspend=True)
        try:
            cmds.bakeResults(
                transforms,
                t=(int(start), int(end)),
                at=trs,
                simulation=True,
                preserveOutsideKeys=True,
            )
        finally:
            cmds.refresh(suspend=False)
        # Disconnect any non-animCurve sources that survived the bake
        # (e.g. AlembicNode connections). Keeps animCurve connections
        # intact since those ARE the baked result.
        for transform in transforms:
            for a in trs:
                plug = "{}.{}".format(transform, a)
                conns = cmds.listConnections(
                    plug, source=True, destination=False,
                    plugs=True, skipConversionNodes=True
                ) or []
                for src_plug in conns:
                    src_node = src_plug.split(".")[0]
                    if cmds.nodeType(src_node).startswith("animCurve"):
                        continue
                    try:
                        cmds.disconnectAttr(src_plug, plug)
                    except Exception:
                        pass

    @staticmethod
    def _import_all_references(log_fn=None):
        """Import every reference in the scene, nested ones included.

        A nested reference can only be imported once its parent has
        been, so this repeats until a pass imports nothing. References
        still left (unloaded, or Maya refused) are reported, not
        swallowed: their nodes stay read-only in what gets exported.

        Returns:
            int: number of references imported.
        """
        imported = 0
        failed = {}
        progress = True
        while progress:
            progress = False
            for ref_node in cmds.ls(type="reference") or []:
                if ref_node.rsplit(":", 1)[-1] == "sharedReferenceNode":
                    continue
                try:
                    if not cmds.referenceQuery(ref_node, isLoaded=True):
                        failed[ref_node] = "not loaded"
                        continue
                    cmds.file(referenceNode=ref_node, importReference=True)
                    imported += 1
                    progress = True
                except Exception as exc:
                    failed[ref_node] = exc
        left = [r for r in failed if cmds.objExists(r)]
        for ref_node in left:
            sys.stderr.write(
                LOG_PREFIX + " Could not import reference {}: {}\n".format(
                    ref_node, failed[ref_node]))
        if left and log_fn:
            log_fn("{} reference(s) could not be imported and stay "
                   "referenced. See Script Editor.".format(len(left)))
        return imported

    def prep_for_ue5_fbx_export(self, geo_roots, rig_roots,
                                start_frame, end_frame, camera=None,
                                skip_mesh_xforms=None):
        """Prepare a Matchmove scene for UE5-friendly FBX export.

        Performs: bake camera, bake animation to joints, remove
        constraints, check joint scales, delete non-deformer history,
        freeze transforms on non-skinned geo, strip namespaces.

        All changes are destructive  -- caller MUST wrap in an undo chunk.

        Args:
            skip_mesh_xforms: optional set of long DAG paths to exclude
                from history deletion (Step 4) and freeze transforms
                (Step 5).  Used for vertex-animated meshes that will be
                converted to blendshapes after prep completes.
        """
        skip_mesh_xforms = skip_mesh_xforms or set()
        trs = ["tx", "ty", "tz", "rx", "ry", "rz", "sx", "sy", "sz"]

        sys.stderr.write(
            LOG_PREFIX + " === prep_for_ue5_fbx_export ===\n")
        sys.stderr.write(
            LOG_PREFIX + "   geo_roots: {}\n".format(geo_roots))
        sys.stderr.write(
            LOG_PREFIX + "   rig_roots: {}\n".format(rig_roots))
        sys.stderr.write(
            LOG_PREFIX + "   frame range: {} - {}\n".format(
                start_frame, end_frame))
        sys.stderr.write(
            LOG_PREFIX + "   camera: {}\n".format(camera))
        sys.stderr.write(
            LOG_PREFIX + "   skip_mesh_xforms: {}\n".format(
                skip_mesh_xforms))

        # --- Import references so nodes become editable ---
        # Referenced nodes are read-only; importing converts them to
        # local nodes.  Safe because caller wraps in an undo chunk.
        if Exporter._import_all_references(log_fn=self.log):
            self._trace("Importing references...")

        # --- Step 0: Bake camera animation ---
        if camera and cmds.objExists(camera):
            Exporter._unlock_for_bake(
                ["{}.{}".format(camera, a) for a in trs],
                log_fn=self.log)
            cmds.bakeResults(
                camera,
                t=(int(start_frame), int(end_frame)),
                at=trs,
                simulation=True,
                preserveOutsideKeys=True,
                minimizeRotation=True,
            )
            self._trace("Baking camera animation...")

        # --- Step 1: Bake animation to skeleton joints ---
        # Must happen first while constraints are still live.
        # Collect joints from rig_roots AND from skinCluster influences
        # on geo_roots.  The deformation skeleton may live outside the
        # rig hierarchy (e.g. GWoman_Joint_GRP vs GenWoman_rig_hrc).
        all_joints = []
        for root in (rig_roots or []):
            if cmds.objExists(root):
                joints = cmds.listRelatives(
                    root, allDescendents=True, type="joint",
                    fullPath=True
                ) or []
                all_joints.extend(joints)
                if cmds.objectType(root) == "joint":
                    all_joints.append(root)

        # Also discover joints that are skin influences on exported
        # geo but live outside the rig_roots hierarchy.
        skin_influence_roots = set()
        for geo_root in (geo_roots or []):
            if not cmds.objExists(geo_root):
                continue
            descendants = cmds.listRelatives(
                geo_root, allDescendents=True, type="transform",
                fullPath=True
            ) or []
            for desc in [cmds.ls(geo_root, long=True)[0]] + descendants:
                shapes = cmds.listRelatives(
                    desc, shapes=True, type="mesh", fullPath=True
                ) or []
                if not shapes:
                    continue
                history = cmds.listHistory(
                    desc, pruneDagObjects=True) or []
                for h in history:
                    if cmds.objectType(h) == "skinCluster":
                        influences = cmds.skinCluster(
                            h, query=True, influence=True
                        ) or []
                        # Resolve to long paths
                        influences = [
                            p for i in influences
                            for p in (cmds.ls(i, long=True) or [i])]
                        for inf in influences:
                            # Walk up to find the topmost joint or
                            # the first non-joint parent's child
                            current = inf
                            while True:
                                parent = cmds.listRelatives(
                                    current, parent=True,
                                    fullPath=True
                                )
                                if (not parent
                                        or cmds.objectType(
                                            parent[0]) != "joint"):
                                    break
                                current = parent[0]
                            skin_influence_roots.add(current)

        # Add any skin influence joints not already covered by
        # rig_roots
        rig_root_set = set()
        for root in (rig_roots or []):
            if cmds.objExists(root):
                rig_root_set.update(
                    cmds.ls(root, long=True) or [])
        added_from_skin = 0
        for inf_root in skin_influence_roots:
            # Check if this joint is already a descendant of
            # a rig_root
            already_covered = False
            long_inf = (cmds.ls(inf_root, long=True) or [inf_root])[0]
            for rr in rig_root_set:
                if long_inf.startswith(rr + "|"):
                    already_covered = True
                    break
            if not already_covered:
                extra_joints = cmds.listRelatives(
                    inf_root, allDescendents=True, type="joint",
                    fullPath=True
                ) or []
                if cmds.objectType(inf_root) == "joint":
                    extra_joints.append(
                        (cmds.ls(inf_root, long=True) or [inf_root])[0])
                all_joints.extend(extra_joints)
                added_from_skin += len(extra_joints)
        if added_from_skin:
            sys.stderr.write(
                LOG_PREFIX + "   Added {} joints from skin "
                "influences outside rig_roots\n".format(
                    added_from_skin))
            sys.stderr.write(
                LOG_PREFIX + "   Skin influence roots: "
                "{}\n".format(list(skin_influence_roots)))

        # De-duplicate preserving order
        seen = set()
        unique_joints = []
        for j in all_joints:
            if j not in seen:
                seen.add(j)
                unique_joints.append(j)
        all_joints = unique_joints

        # Also bake TRS on non-skinned mesh transforms under
        # geo_roots.  These may be driven by constraints, direct
        # connections, expressions, or parenting to animated
        # transforms (e.g. eyeball meshes following eye joints).
        # Baking captures the animation regardless of the driving
        # mechanism, so it survives constraint removal in Step 2.
        nonskinned_meshes = []
        for geo_root in (geo_roots or []):
            if not cmds.objExists(geo_root):
                continue
            descendants = cmds.listRelatives(
                geo_root, allDescendents=True, type="transform",
                fullPath=True
            ) or []
            for desc in [cmds.ls(geo_root, long=True)[0]] + descendants:
                if desc in skip_mesh_xforms:
                    continue
                shapes = cmds.listRelatives(
                    desc, shapes=True, type="mesh", fullPath=True
                ) or []
                if not shapes:
                    continue
                # Skip skinned meshes  -- they animate via skeleton
                history = cmds.listHistory(
                    desc, pruneDagObjects=True) or []
                if cmds.ls(history, type="skinCluster"):
                    continue
                nonskinned_meshes.append(desc)

        if nonskinned_meshes:
            sys.stderr.write(
                LOG_PREFIX + "   Baking {} non-skinned mesh "
                "transform(s)\n".format(len(nonskinned_meshes)))

            # --- PRE-BAKE DIAGNOSTICS ---
            # Two timeline scrubs total (start + end) instead of two
            # per mesh: sample all world positions in bulk, then log.
            cmds.currentTime(int(start_frame), edit=True)
            ws_at_start = {
                cm: cmds.xform(
                    cm, query=True, worldSpace=True,
                    translation=True)
                for cm in nonskinned_meshes}
            cmds.currentTime(int(end_frame), edit=True)
            ws_at_end = {
                cm: cmds.xform(
                    cm, query=True, worldSpace=True,
                    translation=True)
                for cm in nonskinned_meshes}
            for cm in nonskinned_meshes:
                short = cm.split("|")[-1]
                sys.stderr.write(
                    LOG_PREFIX + "   DIAG '{}' PRE-BAKE:\n".format(
                        short))
                # Parent
                par = cmds.listRelatives(
                    cm, parent=True, fullPath=True)
                sys.stderr.write(
                    LOG_PREFIX + "     parent: {}\n".format(
                        par[0] if par else "NONE"))
                ws_a = ws_at_start[cm]
                sys.stderr.write(
                    LOG_PREFIX + "     world pos @ {}: "
                    "{:.3f} {:.3f} {:.3f}\n".format(
                        int(start_frame),
                        ws_a[0], ws_a[1], ws_a[2]))
                ws_b = ws_at_end[cm]
                sys.stderr.write(
                    LOG_PREFIX + "     world pos @ {}: "
                    "{:.3f} {:.3f} {:.3f}\n".format(
                        int(end_frame),
                        ws_b[0], ws_b[1], ws_b[2]))
                # Connections on TRS channels
                for a in trs:
                    plug = "{}.{}".format(cm, a)
                    conns = cmds.listConnections(
                        plug, source=True, destination=False,
                        plugs=True, skipConversionNodes=True
                    ) or []
                    if conns:
                        for src in conns:
                            src_node = src.split(".")[0]
                            sys.stderr.write(
                                LOG_PREFIX + "     {}: {} "
                                "({})\n".format(
                                    a, src,
                                    cmds.nodeType(src_node)))

                # Check for constraint children
                for ctype in ["parentConstraint",
                              "pointConstraint",
                              "orientConstraint",
                              "aimConstraint"]:
                    cons = cmds.listRelatives(
                        cm, children=True, type=ctype,
                        fullPath=True
                    ) or []
                    for c in cons:
                        targets = cmds.parentConstraint(
                            c, query=True, targetList=True
                        ) if ctype == "parentConstraint" else []
                        sys.stderr.write(
                            LOG_PREFIX + "     constraint: {} "
                            "({}), targets: {}\n".format(
                                c.split("|")[-1], ctype,
                                targets))

            cmds.currentTime(int(start_frame), edit=True)

            # Unlock and bake TRS
            Exporter._unlock_for_bake(
                ["{}.{}".format(cm, a)
                 for cm in nonskinned_meshes for a in trs],
                log_fn=self.log)
            cmds.bakeResults(
                nonskinned_meshes,
                t=(int(start_frame), int(end_frame)),
                at=trs,
                simulation=True,
                preserveOutsideKeys=True,
                minimizeRotation=True,
            )

            # --- POST-BAKE DIAGNOSTICS ---
            for cm in nonskinned_meshes:
                short = cm.split("|")[-1]
                sys.stderr.write(
                    LOG_PREFIX + "   DIAG '{}' POST-BAKE:\n".format(
                        short))
                for a in trs:
                    plug = "{}.{}".format(cm, a)
                    conns = cmds.listConnections(
                        plug, source=True, destination=False,
                        plugs=True, skipConversionNodes=True
                    ) or []
                    if conns:
                        for src in conns:
                            src_node = src.split(".")[0]
                            sys.stderr.write(
                                LOG_PREFIX + "     {}: {} "
                                "({})\n".format(
                                    a, src,
                                    cmds.nodeType(src_node)))
                    else:
                        val = cmds.getAttr(plug)
                        sys.stderr.write(
                            LOG_PREFIX + "     {}: NO CONNECTION "
                            "(static={:.4f})\n".format(a, val))

            # Disconnect non-animCurve sources so baked curves
            # are the sole driver.  bakeResults may leave the
            # original constraint output connected alongside
            # the new anim curve  -- when Step 2 deletes the
            # constraint, the channel can lose its driver.
            disconnected_count = 0
            for cm in nonskinned_meshes:
                for a in trs:
                    plug = "{}.{}".format(cm, a)
                    conns = cmds.listConnections(
                        plug, source=True, destination=False,
                        plugs=True, skipConversionNodes=True
                    ) or []
                    for src_plug in conns:
                        src_node = src_plug.split(".")[0]
                        if cmds.nodeType(
                                src_node).startswith("animCurve"):
                            continue
                        try:
                            cmds.disconnectAttr(src_plug, plug)
                            disconnected_count += 1
                            sys.stderr.write(
                                LOG_PREFIX + "     disconnected: "
                                "{} -> {}\n".format(
                                    src_plug, plug))
                        except Exception as exc:
                            sys.stderr.write(
                                LOG_PREFIX + "     FAILED to "
                                "disconnect {} -> {}: {}\n".format(
                                    src_plug, plug, exc))

            # --- POST-DISCONNECT DIAGNOSTICS ---
            sys.stderr.write(
                LOG_PREFIX + "   Disconnected {} non-animCurve "
                "source(s)\n".format(disconnected_count))
            # Verify world pos still correct -- two scrubs total
            # instead of two per mesh.
            cmds.currentTime(int(start_frame), edit=True)
            ws_at_start = {
                cm: cmds.xform(
                    cm, query=True, worldSpace=True,
                    translation=True)
                for cm in nonskinned_meshes}
            cmds.currentTime(int(end_frame), edit=True)
            ws_at_end = {
                cm: cmds.xform(
                    cm, query=True, worldSpace=True,
                    translation=True)
                for cm in nonskinned_meshes}
            for cm in nonskinned_meshes:
                short = cm.split("|")[-1]
                sys.stderr.write(
                    LOG_PREFIX + "   DIAG '{}' POST-DISCONNECT"
                    ":\n".format(short))
                ws_a = ws_at_start[cm]
                ws_b = ws_at_end[cm]
                sys.stderr.write(
                    LOG_PREFIX + "     world pos @ {}: "
                    "{:.3f} {:.3f} {:.3f}\n".format(
                        int(start_frame),
                        ws_a[0], ws_a[1], ws_a[2]))
                sys.stderr.write(
                    LOG_PREFIX + "     world pos @ {}: "
                    "{:.3f} {:.3f} {:.3f}\n".format(
                        int(end_frame),
                        ws_b[0], ws_b[1], ws_b[2]))
                for a in trs:
                    plug = "{}.{}".format(cm, a)
                    conns = cmds.listConnections(
                        plug, source=True, destination=False,
                        plugs=True, skipConversionNodes=True
                    ) or []
                    if conns:
                        for src in conns:
                            src_node = src.split(".")[0]
                            sys.stderr.write(
                                LOG_PREFIX + "     {}: {} "
                                "({})\n".format(
                                    a, src,
                                    cmds.nodeType(src_node)))
                    else:
                        val = cmds.getAttr(plug)
                        sys.stderr.write(
                            LOG_PREFIX + "     {}: NO CONNECTION "
                            "(static={:.4f})\n".format(a, val))
            cmds.currentTime(int(start_frame), edit=True)
            sys.stderr.write(
                LOG_PREFIX + "   Non-skinned mesh bake complete\n")

        # --- Step 1a: Find constraint-driven non-joint transforms ---
        # IK control transforms, locators, and other non-joint nodes
        # under rig_roots may be driven by constraints (e.g. locator
        # → pointConstraint → IK control).  These must be baked
        # alongside joints so their animation survives constraint
        # deletion in Step 2.  Without this, IK controls snap to
        # rest pose and any still-active IK solvers produce wrong
        # results during the FBX plugin's internal re-bake.
        constraint_types = [
            "parentConstraint", "pointConstraint", "orientConstraint",
            "aimConstraint", "scaleConstraint", "poleVectorConstraint",
        ]
        constrained_xforms = []
        constrained_set = set()
        for root in (rig_roots or []):
            if not cmds.objExists(root):
                continue
            for ctype in constraint_types:
                constraints = cmds.listRelatives(
                    root, allDescendents=True, type=ctype,
                    fullPath=True
                ) or []
                for c in constraints:
                    # The constrained node is the constraint's parent
                    parent = cmds.listRelatives(
                        c, parent=True, fullPath=True)
                    if not parent:
                        continue
                    xform = parent[0]
                    if xform in constrained_set:
                        continue
                    # Skip joints  -- they're already in all_joints
                    if cmds.objectType(xform) == "joint":
                        continue
                    constrained_set.add(xform)
                    constrained_xforms.append(xform)
        if constrained_xforms:
            sys.stderr.write(
                LOG_PREFIX + "   Found {} constraint-driven "
                "transform(s) to bake\n".format(
                    len(constrained_xforms)))
            for cx in constrained_xforms[:10]:
                sys.stderr.write(
                    LOG_PREFIX + "     {}\n".format(cx))
            if len(constrained_xforms) > 10:
                sys.stderr.write(
                    LOG_PREFIX + "     ... and {} more\n".format(
                        len(constrained_xforms) - 10))

        sys.stderr.write(
            LOG_PREFIX + " Step 1: Bake animation\n")

        # Combine joints and constrained transforms into one bake
        # pass.  simulation=True evaluates the full DG at each frame,
        # capturing the correct result regardless of evaluation order.
        all_bake_nodes = list(all_joints) + constrained_xforms
        if all_bake_nodes:
            sys.stderr.write(
                LOG_PREFIX + "   Baking {} joint(s) + {} "
                "constrained transform(s)\n".format(
                    len(all_joints), len(constrained_xforms)))
            self._trace("Baking animation...")
            # Unlock TRS channels before baking
            Exporter._unlock_for_bake(
                ["{}.{}".format(node, a)
                 for node in all_bake_nodes for a in trs],
                log_fn=self.log)
            cmds.bakeResults(
                all_bake_nodes,
                t=(int(start_frame), int(end_frame)),
                at=trs,
                simulation=True,
                preserveOutsideKeys=True,
                minimizeRotation=True,
            )
            sys.stderr.write(
                LOG_PREFIX + "   Bake complete\n")
        else:
            sys.stderr.write(
                LOG_PREFIX + "   WARNING: No joints found under "
                "rig_roots!\n")

        # --- Step 2: Remove constraints ---
        constraints_removed = 0
        for root in (rig_roots or []):
            if not cmds.objExists(root):
                continue
            for ctype in constraint_types:
                constraints = cmds.listRelatives(
                    root, allDescendents=True, type=ctype,
                    fullPath=True
                ) or []
                for c in constraints:
                    if cmds.objExists(c):
                        try:
                            cmds.delete(c)
                            constraints_removed += 1
                        except Exception:
                            pass
        if constraints_removed:
            self._trace("Removing constraints...")

        # Disconnect non-animCurve sources on all baked nodes
        for node in all_bake_nodes:
            for a in trs:
                plug = "{}.{}".format(node, a)
                conns = cmds.listConnections(
                    plug, source=True, destination=False,
                    plugs=True, skipConversionNodes=True
                ) or []
                for src_plug in conns:
                    src_node = src_plug.split(".")[0]
                    if cmds.nodeType(src_node).startswith("animCurve"):
                        continue
                    try:
                        cmds.disconnectAttr(src_plug, plug)
                    except Exception:
                        pass

        # --- Step 3: Check joint scale ---
        cmds.currentTime(start_frame, edit=True)
        for jnt in all_joints:
            sx, sy, sz = cmds.getAttr("{}.scale".format(jnt))[0]
            if not (abs(sx - 1.0) < 1e-4
                    and abs(sy - 1.0) < 1e-4
                    and abs(sz - 1.0) < 1e-4):
                short = jnt.split("|")[-1].split(":")[-1]
                sys.stderr.write(
                    LOG_PREFIX + " WARNING: Joint '{}' has non-unit "
                    "scale ({:.3f}, {:.3f}, {:.3f})\n".format(
                        short, sx, sy, sz))

        # --- Step 4: Delete non-deformer history on meshes ---
        all_roots = list(geo_roots or []) + list(rig_roots or [])
        all_mesh_xforms = []
        for root in all_roots:
            if not cmds.objExists(root):
                sys.stderr.write(
                    LOG_PREFIX + " Step 4: root '{}' does not "
                    "exist!\n".format(root))
                continue
            descendants = cmds.listRelatives(
                root, allDescendents=True, type="transform",
                fullPath=True
            ) or []
            seen_mesh_xforms = set(all_mesh_xforms)
            # The root by its long name, like its descendants: the
            # skip and baked sets it is checked against are long paths.
            for desc in cmds.ls(root, long=True)[:1] + descendants:
                shapes = cmds.listRelatives(
                    desc, shapes=True, type="mesh", fullPath=True
                ) or []
                if shapes and desc not in seen_mesh_xforms:
                    seen_mesh_xforms.add(desc)
                    all_mesh_xforms.append(desc)

        sys.stderr.write(
            LOG_PREFIX + " Step 4: Delete non-deformer history\n")
        sys.stderr.write(
            LOG_PREFIX + "   Found {} mesh transforms\n".format(
                len(all_mesh_xforms)))
        # Log skinCluster status for each mesh
        for mx in all_mesh_xforms:
            history = cmds.listHistory(
                mx, pruneDagObjects=True) or []
            skins = [h for h in history
                     if cmds.objectType(h) == "skinCluster"]
            short = mx.split("|")[-1]
            if skins:
                for sc in skins:
                    inf_count = len(
                        cmds.skinCluster(
                            sc, query=True, influence=True
                        ) or [])
                    sys.stderr.write(
                        LOG_PREFIX + "     '{}' -> skinCluster '{}' "
                        "({} influences)\n".format(
                            short, sc, inf_count))
            else:
                sys.stderr.write(
                    LOG_PREFIX + "     '{}' -> no skinCluster\n".format(
                        short))

        history_deleted = 0
        baked_mesh_set = set(
            nonskinned_meshes) if nonskinned_meshes else set()
        for mesh_xform in all_mesh_xforms:
            if mesh_xform in skip_mesh_xforms:
                continue
            if mesh_xform in baked_mesh_set:
                continue
            try:
                cmds.bakePartialHistory(
                    mesh_xform, prePostDeformers=True)
                history_deleted += 1
            except Exception:
                pass
        if history_deleted:
            self._trace("Cleaning up history...")

        # Verify skinClusters survived Step 4
        sys.stderr.write(
            LOG_PREFIX + " Step 4 POST-CHECK: skinCluster status "
            "after history bake\n")
        for mx in all_mesh_xforms:
            history = cmds.listHistory(
                mx, pruneDagObjects=True) or []
            skins = [h for h in history
                     if cmds.objectType(h) == "skinCluster"]
            short = mx.split("|")[-1]
            if skins:
                for sc in skins:
                    inf_count = len(
                        cmds.skinCluster(
                            sc, query=True, influence=True
                        ) or [])
                    sys.stderr.write(
                        LOG_PREFIX + "     '{}' -> skinCluster '{}' "
                        "({} influences) OK\n".format(
                            short, sc, inf_count))
            else:
                sys.stderr.write(
                    LOG_PREFIX + "     '{}' -> LOST skinCluster "
                    "after Step 4!\n".format(short))

        # --- Step 5: Freeze transforms on non-skinned non-joint geo ---
        # Build set of meshes with baked anim curves (from the
        # non-skinned mesh bake above) so we don't freeze them.
        baked_mesh_set = set(nonskinned_meshes) if nonskinned_meshes else set()
        transforms_frozen = 0
        for mesh_xform in all_mesh_xforms:
            if mesh_xform in skip_mesh_xforms:
                continue
            if mesh_xform in baked_mesh_set:
                continue
            # Constraint-driven transforms were baked to keys in Step 1;
            # freezing one would add its values on top of its own keys.
            if mesh_xform in constrained_set:
                continue
            # Skip skinned meshes
            history = cmds.listHistory(
                mesh_xform, pruneDagObjects=True
            ) or []
            has_skin = any(
                cmds.objectType(h) == "skinCluster" for h in history)
            if has_skin:
                continue
            # Skip transforms with child joints
            child_joints = cmds.listRelatives(
                mesh_xform, allDescendents=True, type="joint"
            ) or []
            if child_joints:
                continue
            try:
                cmds.makeIdentity(
                    mesh_xform, apply=True,
                    translate=True, rotate=True, scale=True, normal=0)
                transforms_frozen += 1
            except Exception:
                pass
        if transforms_frozen:
            self._trace("Freezing transforms...")

        # Verify skinClusters survived Step 5
        sys.stderr.write(
            LOG_PREFIX + " Step 5 POST-CHECK: skinCluster status "
            "after freeze transforms\n")
        sc_after_5 = cmds.ls(type="skinCluster") or []
        sys.stderr.write(
            LOG_PREFIX + "   Total skinClusters in scene: "
            "{}\n".format(len(sc_after_5)))
        for sc in sc_after_5:
            inf_count = len(
                cmds.skinCluster(
                    sc, query=True, influence=True) or [])
            geo = cmds.skinCluster(
                sc, query=True, geometry=True) or []
            sys.stderr.write(
                LOG_PREFIX + "     '{}': {} influences, "
                "geo={}\n".format(sc, inf_count, geo))

        # --- Step 6: Strip namespaces ---
        all_ns = cmds.namespaceInfo(
            listOnlyNamespaces=True, recurse=True
        ) or []
        skip_ns = {"UI", "shared"}
        all_ns = [ns for ns in all_ns if ns not in skip_ns]
        # Sort longest-first for nested namespaces
        all_ns.sort(key=len, reverse=True)

        namespaces_stripped = 0
        # References were force-imported at the top of this function,
        # so the per-node referenced check can only hit if one of
        # those imports failed.  Skip the (potentially 10k+ node)
        # scan entirely when no reference nodes remain.
        refs_left = [r for r in (cmds.ls(type="reference") or [])
                     if r != "sharedReferenceNode"]
        for ns in all_ns:
            try:
                has_referenced = False
                if refs_left:
                    ns_contents = cmds.namespaceInfo(
                        ns, listNamespace=True
                    ) or []
                    for node in ns_contents:
                        if not cmds.objExists(node):
                            continue
                        try:
                            if cmds.referenceQuery(
                                    node, isNodeReferenced=True):
                                has_referenced = True
                                break
                        except RuntimeError:
                            pass
                if has_referenced:
                    sys.stderr.write(
                        LOG_PREFIX + " Skipping namespace "
                        "'{}' (referenced)\n".format(ns))
                    continue
                cmds.namespace(
                    removeNamespace=ns, mergeNamespaceWithRoot=True)
                namespaces_stripped += 1
            except Exception:
                pass
        if namespaces_stripped:
            self._trace("Stripping namespaces...")

        # Verify skinClusters survived Step 6
        sys.stderr.write(
            LOG_PREFIX + " Step 6 POST-CHECK: skinCluster status "
            "after namespace strip\n")
        sc_after_6 = cmds.ls(type="skinCluster") or []
        sys.stderr.write(
            LOG_PREFIX + "   Total skinClusters in scene: "
            "{}\n".format(len(sc_after_6)))
        for sc in sc_after_6:
            inf_count = len(
                cmds.skinCluster(
                    sc, query=True, influence=True) or [])
            geo = cmds.skinCluster(
                sc, query=True, geometry=True) or []
            sys.stderr.write(
                LOG_PREFIX + "     '{}': {} influences, "
                "geo={}\n".format(sc, inf_count, geo))

        # --- Step 7: Delete ALL dagPose nodes ---
        # dagPose (bindPose) nodes store the rest-pose of each
        # influence and every ancestor transform must be registered.
        # Complex rigs often have incomplete dagPose definitions that
        # cause the FBX exporter to fail silently (meshes export but
        # don't animate).  Patching existing dagPose nodes with
        # addToPose can corrupt the stored bind pose.
        #
        # The safest approach: delete every dagPose in the scene.
        # The FBX plugin's built-in bake (FBXExportBakeComplexAnimation)
        # will re-evaluate animation from the baked anim curves on
        # joints  -- it does not need a dagPose to do this.  Removing
        # dagPose eliminates "not part of the BindPose definition"
        # errors entirely.
        sys.stderr.write(
            LOG_PREFIX + " Step 7: Delete dagPose nodes\n")
        dag_poses = cmds.ls(type="dagPose") or []
        if dag_poses:
            sys.stderr.write(
                LOG_PREFIX + "   Deleting {} dagPose node(s): "
                "{}\n".format(len(dag_poses), dag_poses))
            cmds.delete(dag_poses)
            self._trace("Removing bind pose nodes...")
        else:
            sys.stderr.write(
                LOG_PREFIX + "   No dagPose nodes found\n")

    def detect_vertex_anim_meshes(self, geo_roots, start_frame, end_frame):
        """Detect meshes with per-vertex animation under geo_roots.

        Compares every point across 4 frames (start, 1/3, 2/3,
        end) to find meshes with real vertex deformation (vs.
        AlembicNode only driving TRS).  Multiple sample frames avoid
        false negatives when a mesh returns to rest pose at the
        endpoints.  Read-only  -- does not modify the scene.

        Args:
            geo_roots: list of root transforms to search under.
            start_frame: first frame to sample.
            end_frame: last frame to sample.

        Returns:
            set of long DAG paths (mesh transforms) with vertex animation.
        """
        geo_roots = geo_roots or []
        # Collect mesh transforms under all roots
        mesh_xforms = []
        seen_mesh_xforms = set()
        for root in geo_roots:
            if not cmds.objExists(root):
                continue
            descendants = cmds.listRelatives(
                root, allDescendents=True, type="transform",
                fullPath=True
            ) or []
            for desc in [cmds.ls(root, long=True)[0]] + descendants:
                shapes = cmds.listRelatives(
                    desc, shapes=True, type="mesh", fullPath=True
                ) or []
                # Filter out intermediate (orig) shapes
                shapes = [
                    s for s in shapes
                    if not cmds.getAttr(s + ".intermediateObject")
                ]
                if shapes and desc not in seen_mesh_xforms:
                    seen_mesh_xforms.add(desc)
                    mesh_xforms.append(desc)

        # Exclude meshes driven by a skinCluster  -- their vertices move
        # due to skeletal deformation, not Alembic vertex caching.
        skinned = set()
        for xform in mesh_xforms:
            history = cmds.listHistory(
                xform, pruneDagObjects=True) or []
            if cmds.ls(history, type="skinCluster"):
                skinned.add(xform)
        mesh_xforms = [m for m in mesh_xforms if m not in skinned]

        vertex_anim_set = set()
        if not mesh_xforms:
            return vertex_anim_set

        sf = int(start_frame)
        ef = int(end_frame)

        # Sample at start, 1/3, 2/3, and end for robust detection
        # (avoids missing meshes that return to rest pose at
        # endpoints). Never outside the range: a one-frame export has
        # one sample and so nothing to compare.
        sample_frames = sorted(set([
            sf,
            sf + max(0, ef - sf) // 3,
            sf + max(0, ef - sf) * 2 // 3,
            max(sf, ef),
        ]))

        def _points(shp):
            # Every point, in one call: a handful of sample vertices
            # missed local deformation (a blink, a mouth).
            return cmds.xform(
                shp + ".vtx[*]", query=True, objectSpace=True,
                translation=True) or []

        original_time = cmds.currentTime(query=True)
        try:
            # Collect reference positions at first sample frame
            cmds.currentTime(sample_frames[0], edit=True)
            positions_ref = {}  # {long_name: (shape, [x, y, z, ...])}
            for xform in mesh_xforms:
                shapes = cmds.listRelatives(
                    xform, shapes=True, type="mesh", fullPath=True
                ) or []
                for shp in shapes:
                    try:
                        if cmds.getAttr(shp + ".intermediateObject"):
                            continue
                    except Exception:
                        pass
                    # Nothing feeding inMesh: the points are the
                    # shape's own and cannot move over time.
                    if not cmds.listConnections(
                            shp + ".inMesh", source=True,
                            destination=False):
                        break
                    pts = _points(shp)
                    if pts:
                        positions_ref[xform] = (shp, pts)
                    break  # one non-intermediate shape is enough

            # Compare against remaining sample frames
            for sample_frame in sample_frames[1:]:
                if not positions_ref:
                    break
                cmds.currentTime(sample_frame, edit=True)
                still_checking = {}
                for long_name, (shp, pts_a) in positions_ref.items():
                    pts_b = _points(shp)
                    if len(pts_b) != len(pts_a) or any(
                            abs(a - b) > 1e-5
                            for a, b in zip(pts_a, pts_b)):
                        vertex_anim_set.add(long_name)
                    else:
                        still_checking[long_name] = (shp, pts_a)
                positions_ref = still_checking
        finally:
            cmds.currentTime(original_time, edit=True)
        return vertex_anim_set

    def prepare_face_track_for_export(self, picked_nodes, start_frame,
                                       end_frame):
        """Traverse picked groups, classify descendants, and prepare for FBX.

        For each picked node, recursively finds leaf transforms and classifies
        them as vertex-animated (Alembic), anim-curve-driven, or static.
        Vertex-animated meshes are converted to blendshapes. Anim-curve
        transforms are baked in-place.

        Returns:
            dict with keys: select_for_export, base_meshes,
                vertex_anim_count, anim_curve_count, static_count
        """
        select_for_export = []
        base_meshes = []
        vertex_anim_count = 0
        anim_curve_count = 0
        static_count = 0

        def _collect_leaves(node):
            """Recursively collect leaf transforms (meshes or animated xforms)."""
            leaves = []
            mesh_shapes = cmds.listRelatives(
                node, shapes=True, type="mesh", fullPath=True
            ) or []
            # Filter out intermediate (orig) shapes
            mesh_shapes = [
                s for s in mesh_shapes
                if not cmds.getAttr(s + ".intermediateObject")
            ]

            if mesh_shapes:
                leaves.append(node)
            else:
                children = cmds.listRelatives(
                    node, children=True, type="transform", fullPath=True
                ) or []
                if children:
                    for child in children:
                        leaves.extend(_collect_leaves(child))
                else:
                    # Non-mesh leaf (locator, null, etc.)  -- only
                    # include if it has driven transforms
                    if self._has_driven_transforms(node):
                        leaves.append(node)
            return leaves

        # Phase 1: collect all leaf transforms
        all_leaves = []
        for picked in picked_nodes:
            if not cmds.objExists(picked):
                sys.stderr.write(
                    LOG_PREFIX + " '{}' not found, "
                    "skipping.\n".format(picked))
                continue
            all_leaves.extend(_collect_leaves(picked))

        # De-duplicate preserving order
        seen = set()
        unique_leaves = []
        for leaf in all_leaves:
            long_name = cmds.ls(leaf, long=True)[0]
            if long_name not in seen:
                seen.add(long_name)
                unique_leaves.append(leaf)

        self._trace("Classifying geometry...")
        sys.stderr.write(
            LOG_PREFIX + " Found {} leaf transforms to classify.\n".format(
            len(unique_leaves)))

        # Phase 2a: batch vertex-animation detection
        vertex_anim_set = self.detect_vertex_anim_meshes(
            picked_nodes, start_frame, end_frame)

        # Phase 2b: classify and process each leaf
        to_bake = []
        for leaf in unique_leaves:
            long_name = cmds.ls(leaf, long=True)[0]
            short_name = leaf.split("|")[-1]

            if long_name in vertex_anim_set:
                conv = self.convert_abc_to_blendshape(
                    leaf, start_frame, end_frame)
                select_for_export.append(conv["base_mesh"])
                base_meshes.append(conv["base_mesh"])
                vertex_anim_count += 1

            elif self._has_driven_transforms(leaf):
                to_bake.append(leaf)
                select_for_export.append(leaf)
                anim_curve_count += 1

            else:
                select_for_export.append(leaf)
                static_count += 1

        # One batched bake: simulation=True plays the timeline once
        # per bakeResults call, so baking all driven leaves together
        # avoids one full playthrough per leaf.
        if to_bake:
            self._bake_transform_curves(
                to_bake, start_frame, end_frame, log_fn=self.log)

        self._trace(
            "Classification: {} blendshape, {} animated, "
            "{} static".format(
                vertex_anim_count, anim_curve_count, static_count))

        return {
            "select_for_export": select_for_export,
            "base_meshes": base_meshes,
            "vertex_anim_count": vertex_anim_count,
            "anim_curve_count": anim_curve_count,
            "static_count": static_count,
        }

    def export_playblast(self, file_path, camera, start_frame, end_frame,
                         camera_track_mode=False, face_track_mode=False,
                         matchmove_geo=None,
                         holdout_geo=None,
                         checker_scale=8, checker_color=None,
                         checker_opacity=70, raw_playblast=False,
                         render_raw_srgb=True,
                         wireframe_shader=False,
                         wireframe_shader_geo=None,
                         msaa_16=False,
                         motion_blur=True,
                         far_clip=800000,
                         png_mode=False,
                         mp4_mode=False,
                         mp4_output=None,
                         show_hud=False,
                         composite_plate_path=None,
                         composite_color_path=None,
                         composite_matte_path=None,
                         composite_tmp_dir=None,
                         composite_wireframe_overlay=False,
                         composite_wireframe_geo=None,
                         composite_wireframe_opacity=0.9,
                         composite_wireframe_color=(0.6, 0.1, 0.1),
                         resolution=None,
                         shot_name=None,
                         rig_roots=None):
        """Export a QC playblast.

        Supports H.264 .mov (via QuickTime), PNG image sequence, or
        H.264 .mp4 (via bundled ffmpeg on Windows).

        Args:
            camera_track_mode: If True, applies Camera Track viewport
                overrides (wireframe, AA).
            matchmove_geo: Optional list of geo root transforms for the
                Matchmove tab.  When provided, forces display layers
                visible, isolates only these geo roots, sets smooth
                shaded display, and applies a UV checker overlay.
            holdout_geo: Optional list of static geo roots (the
                Matchmove tab's Static Geo picks).  Rendered alongside
                matchmove_geo with a useBackground shader, so they read
                as the plate but still write depth -- a wall or floor
                cuts away the character behind it.  Ignored when
                matchmove_geo is empty or raw_playblast is on.
            raw_playblast: If True, skips ALL viewport modifications.
                The playblast uses the user's current VP2.0 settings
                 -- only the camera is switched to cam_main.
            wireframe_shader: If True, applies a useBackground shader
                to all meshes under wireframe_shader_geo and sets the
                viewport to wireframe-on-shaded mode.
            wireframe_shader_geo: List of geo root transforms (or single
                node) whose descendant meshes receive the useBackground
                shader.
            png_mode: If True, exports PNG image sequence instead of
                H.264 .mov.  Skips QuickTime validation.
            mp4_mode: If True, playblasts to temp PNG sequence then
                encodes to H.264 .mp4 via bundled ffmpeg (Windows only).
            mp4_output: Full path to the output .mp4 file.  Required
                when mp4_mode is True.
            rig_roots: Optional list of rig root transforms.  With
                show_hud, each rig's name and version are read from its
                Notes field and burned in at the top-right.
        """
        matchmove_geo = [
            g for g in (matchmove_geo or []) if g and cmds.objExists(g)
        ]
        holdout_geo = [
            g for g in (holdout_geo or [])
            if g and cmds.objExists(g) and g not in matchmove_geo
        ]
        if resolution is None:
            resolution = self._get_image_plane_resolution(camera)
        pb_width, pb_height = resolution
        # The burn-in names the source plate size, not the capped
        # review-movie size.
        hud_resolution = tuple(resolution)
        # Cap width at 1920, scaling height to preserve aspect ratio.
        if pb_width > 1920:
            pb_height = int(round(pb_height * 1920.0 / pb_width))
            pb_width = 1920
        # Viewport background is a global user preference, not scene
        # state -- if a composite pass throws mid-way the normal
        # restore path is skipped, so these sentinels let the finally
        # below put it back.  The composite branch sets them and the
        # in-line restore clears them back to None once handled.
        original_bg = None
        original_bg_top = None
        original_bg_bottom = None
        original_gradient = None
        # The forced QC background is saved separately from the composite
        # sentinels above: the composite branch nests INSIDE it, saving
        # and restoring the blue we set, so sharing one set of sentinels
        # would leave the artist's own background lost behind ours.
        qc_bg_saved = None
        # Everything the viewport-restore finally below reads, set up
        # front so that restore also runs (as a no-op for anything
        # not yet changed) when the setup code itself throws.
        model_panel = None
        original_cam = None
        original_pan_zoom = None
        original_far_clip = None
        original_grid = None
        original_sel = None
        original_hud_vis = {}
        hud_names_to_remove = []
        original_font_mode = None
        original_font_size = None
        original_culling = {}
        original_display = None
        original_aa = None
        original_msaa_count = None
        original_smooth_wire = None
        original_editor_vis = {}
        original_ct_wos = None
        original_ct_shading = {}
        ct_bg_shader_nodes = []
        original_layer_vis = {}
        original_layer_playback = {}
        original_isolate_state = False
        original_isolate_members = None
        original_mm_display = None
        original_mm_wos = None
        original_mm_smooth_wire = None
        original_mm_aa = None
        original_mm_msaa_count = None
        original_mm_motion_blur = None
        original_shading = {}
        checker_nodes = []
        original_display_textures = None
        original_display_lights = None
        original_use_default_mtl = None
        original_image_plane = None
        original_nurbs_curves = None
        original_shadows = None
        holdout_shading = {}
        holdout_vis = {}
        auto_qc_crown = None
        original_flat_lighting = None
        try:
            try:
                # Validate format availability
                pb_format = None
                if mp4_mode:
                    pb_format = "image"
                    if not self._find_ffmpeg():
                        if sys.platform == "win32":
                            fix_msg = (
                                "How to fix:\n"
                                "Re-install Export Genie by dragging "
                                "the .py file (from the folder "
                                "containing bin/) into Maya's "
                                "viewport.\n\n"
                                "Expected location:\n"
                                "{}".format(
                                    os.path.join(
                                        os.path.dirname(
                                            os.path.abspath(__file__)),
                                        "bin", "win", "ffmpeg.exe")))
                        else:
                            fix_msg = (
                                "How to fix:\n"
                                "Install ffmpeg via your system "
                                "package manager:\n"
                                "  macOS:  brew install ffmpeg\n"
                                "  Linux:  sudo apt install ffmpeg")
                        cmds.confirmDialog(
                            title="Cannot Create QC Movie",
                            message=(
                                "Export Genie {}\n\n"
                                "ffmpeg was not found.\n\n"
                                "The H.264 .mp4 format requires "
                                "ffmpeg.\n\n"
                                "{}".format(TOOL_VERSION, fix_msg)),
                            button=["OK"],
                        )
                        return False
                    self._trace("Checking for ffmpeg...")
                elif png_mode:
                    pb_format = "image"
                    self._trace("Setting up viewport...")
                else:
                    pb_format, diag = self._validate_playblast_format()
                    self._trace("Setting up viewport...")

                    if pb_format is None:
                        # Build a clear, non-technical message
                        if sys.platform == "win32":
                            qt_info = self._check_quicktime_windows()
                            if not qt_info["registry_found"]:
                                msg = (
                                    "QuickTime is not installed.\n\n"
                                    "The QC movie export needs Apple QuickTime "
                                    "to create .mov files.\n\n"
                                    "How to fix:\n"
                                    "  1. Download QuickTime 7.7.9 for Windows "
                                    "from apple.com\n"
                                    "  2. Run the installer and make sure "
                                    "'QuickTime Essentials' is checked\n"
                                    "  3. Close and reopen Maya")
                            elif not qt_info["qts_found"]:
                                msg = (
                                    "QuickTime is only partially installed.\n\n"
                                    "Maya found a QuickTime entry on this "
                                    "machine, but the core files are missing "
                                    "from disk.\n\n"
                                    "How to fix:\n"
                                    "  1. Uninstall QuickTime from "
                                    "Add/Remove Programs\n"
                                    "  2. Reinstall QuickTime 7.7.9 for "
                                    "Windows\n"
                                    "  3. Close and reopen Maya")
                            else:
                                msg = (
                                    "QuickTime is installed, but Maya cannot "
                                    "use it.\n\n"
                                    "The QuickTime files are on disk but Maya "
                                    "does not see the .mov format.\n\n"
                                    "How to fix:\n"
                                    "  1. Close and reopen Maya (this is "
                                    "required after installing QuickTime)\n"
                                    "  2. If that doesn't work, uninstall "
                                    "QuickTime, reinstall it using the "
                                    "'Full' option, and reopen Maya")
                        else:
                            msg = (
                                "No .mov format is available.\n\n"
                                "AVFoundation should be built-in on macOS. "
                                "Go to Windows > Settings/Preferences > "
                                "Plug-in Manager and check that media "
                                "plugins are loaded.")
                        cmds.confirmDialog(
                            title="Cannot Create QC Movie",
                            message="Export Genie {}\n\n{}".format(
                                TOOL_VERSION, msg),
                            button=["OK"],
                        )
                        return False

                # Find a visible model panel for the playblast.
                model_panel = None
                for panel in (cmds.getPanel(visiblePanels=True) or []):
                    if cmds.getPanel(typeOf=panel) == "modelPanel":
                        model_panel = panel
                        break
                if not model_panel:
                    panels = cmds.getPanel(type="modelPanel") or []
                    if panels:
                        model_panel = panels[0]

                # Switch camera and ensure this panel has focus so
                # cmds.playblast renders from it (not from whichever
                # panel the user last clicked in).
                original_cam = None
                original_pan_zoom = None
                if camera and model_panel:
                    original_cam = cmds.modelPanel(
                        model_panel, query=True, camera=True
                    )
                    cmds.lookThru(model_panel, camera)
                    try:
                        cmds.setFocus(model_panel)
                    except Exception:
                        pass

                # Disable 2D pan/zoom  -- animation aid, not for QC renders.
                # Extend far clipping plane so distant geometry is visible.
                original_far_clip = None
                if camera:
                    cam_shapes = cmds.listRelatives(
                        camera, shapes=True, type="camera") or []
                    if cam_shapes:
                        try:
                            original_pan_zoom = cmds.getAttr(
                                cam_shapes[0] + ".panZoomEnabled")
                            cmds.setAttr(
                                cam_shapes[0] + ".panZoomEnabled", False)
                        except Exception:
                            pass
                        if not self.keep_clip:
                            try:
                                original_far_clip = cmds.getAttr(
                                    cam_shapes[0] + ".farClipPlane")
                                cmds.setAttr(
                                    cam_shapes[0] + ".farClipPlane",
                                    far_clip)
                            except Exception:
                                pass

                # Hide the grid for all QC renders.
                original_grid = None
                if model_panel:
                    try:
                        original_grid = cmds.modelEditor(
                            model_panel, query=True, grid=True)
                        cmds.modelEditor(
                            model_panel, edit=True, grid=False)
                    except Exception:
                        pass

                # Force the blue background for all QC renders, so the movie
                # does not inherit whatever background the artist happens to
                # be working in. Skipped under raw_playblast, whose whole
                # promise ("Use Current Viewport Settings") is that the
                # artist's own viewport is left alone.
                if not raw_playblast:
                    qc_bg_saved = Exporter._apply_qc_background()

                # Clear selection so no highlight appears in the playblast
                original_sel = cmds.ls(selection=True)
                cmds.select(clear=True)

                # Resolve per-frame focal length for the metadata overlay.
                # Sampled at every rendered frame so a lens animated over
                # the shot burns in the right value on each frame instead
                # of one value for the whole clip.  getAttr(time=) reads
                # the attribute at that time without scrubbing the scene.
                hud_focal_lengths = None
                if camera and show_hud:
                    cam_shapes = cmds.listRelatives(
                        camera, shapes=True, type="camera") or []
                    if cam_shapes:
                        fl_attr = cam_shapes[0] + ".focalLength"
                        try:
                            n_frames = (int(end_frame)
                                        - int(start_frame) + 1)
                            # Static lens (no incoming connection): one
                            # read instead of a timed DG evaluation per
                            # frame.
                            if cmds.listConnections(
                                    fl_attr, source=True,
                                    destination=False):
                                hud_focal_lengths = [
                                    cmds.getAttr(fl_attr, time=frame)
                                    for frame in range(
                                        int(start_frame),
                                        int(end_frame) + 1)
                                ]
                            else:
                                hud_focal_lengths = (
                                    [cmds.getAttr(fl_attr)] * n_frames)
                        except Exception:
                            pass

                # Top-left HUD label = the shot/export name the artist
                # typed (e.g. "AVAL0007_pl01_charMM_v04"). Comes from the
                # caller; we no longer derive it from the image plane
                # path so the HUD reflects the export context, not
                # whichever plate happens to be loaded on the camera.
                hud_plate_name = shot_name or ""

                # Top-right HUD = rig name / version, read from each rig
                # root's Notes field.  Resolved once here rather than per
                # encode call so the scene is walked a single time.
                hud_rig_lines = (
                    self._read_rig_note_lines(rig_roots) if show_hud else [])
                if hud_rig_lines:
                    sys.stderr.write(
                        LOG_PREFIX + " Rig HUD: {}\n".format(
                            "   ".join(hud_rig_lines)))

                # --- HUD overlay for frame / focal length ---
                original_hud_vis = {}
                hud_names_to_remove = []
                original_font_mode = None
                original_font_size = None

                if show_hud:
                    # Bump VP2.0 HUD font to max (24) for readability
                    try:
                        original_font_mode = cmds.displayPref(
                            query=True, fontSettingMode=True)
                        original_font_size = cmds.displayPref(
                            query=True, defaultFontSize=True)
                        cmds.displayPref(fontSettingMode=2,
                                         defaultFontSize=24)
                        cmds.refresh(force=True)
                    except Exception:
                        pass

                    # Save and hide all existing HUDs
                    existing_huds = (
                        cmds.headsUpDisplay(listHeadsUpDisplays=True) or [])
                    for hud_name in existing_huds:
                        try:
                            original_hud_vis[hud_name] = cmds.headsUpDisplay(
                                hud_name, query=True, visible=True)
                            cmds.headsUpDisplay(
                                hud_name, edit=True, visible=False)
                        except Exception:
                            pass

                    # Resolve camera shape for focal length
                    hud_cam_shape = None
                    if camera:
                        cam_shapes = cmds.listRelatives(
                            camera, shapes=True, type="camera") or []
                        if cam_shapes:
                            hud_cam_shape = cam_shapes[0]

                    # Frame number HUD (bottom-center)
                    hud_frame = "ExportGenie_FrameHUD"
                    if cmds.headsUpDisplay(hud_frame, exists=True):
                        cmds.headsUpDisplay(hud_frame, remove=True)
                    cmds.headsUpDisplay(
                        hud_frame, section=7,
                        block=cmds.headsUpDisplay(nextFreeBlock=7),
                        label="",
                        labelFontSize="large",
                        dataFontSize="large",
                        blockSize="large",
                        command=lambda: int(cmds.currentTime(query=True)),
                        attachToRefresh=True,
                    )
                    hud_names_to_remove.append(hud_frame)

                    # Focal length HUD (bottom-right)
                    if hud_cam_shape:
                        hud_fl = "ExportGenie_FocalLengthHUD"
                        if cmds.headsUpDisplay(hud_fl, exists=True):
                            cmds.headsUpDisplay(hud_fl, remove=True)
                        fl_shape = hud_cam_shape
                        cmds.headsUpDisplay(
                            hud_fl, section=8,
                            block=cmds.headsUpDisplay(nextFreeBlock=8),
                            label="",
                            labelFontSize="large",
                            blockSize="large",
                            command=lambda: "FL {:.1f}".format(
                                cmds.getAttr(
                                    fl_shape + ".focalLength")),
                            attachToRefresh=True,
                        )
                        hud_names_to_remove.append(hud_fl)

                # Playblast color management. When render_raw_srgb is True
                # the Preferences > Color Management > Playblast view
                # transform is set to Raw (sRGB). Done here, before any
                # pass renders, so the MM/FT composite passes get it too
                # (they used to render before it was set). Not restored
                # here: exports put it back with the scene snapshot, and
                # Render Preview leaves it set, as before.
                if render_raw_srgb:
                    self._ensure_playblast_raw_srgb()

                # --- Backface culling (all playblast paths) ---
                # Set to Full (3) on every mesh shape so back faces are
                # culled in wireframe, shaded, and textured views alike.
                original_culling = {}
                if not raw_playblast:
                    # noIntermediate: orig/intermediate shapes never draw,
                    # so toggling them only churns VP2 state.  Skip meshes
                    # already at Full -- each setAttr dirties the viewport.
                    for mesh in (cmds.ls(
                            type="mesh", long=True,
                            noIntermediate=True) or []):
                        try:
                            val = cmds.getAttr(
                                mesh + ".backfaceCulling")
                            if val != 3:
                                original_culling[mesh] = val
                                cmds.setAttr(
                                    mesh + ".backfaceCulling", 3)
                        except Exception:
                            pass


                # --- Camera Track overrides (wireframe + AA) ---
                original_display = None
                original_aa = None
                original_msaa_count = None
                original_smooth_wire = None
                original_editor_vis = {}
                original_ct_wos = None
                original_ct_shading = {}
                ct_bg_shader_nodes = []

                if camera_track_mode and model_panel and not raw_playblast:
                    if wireframe_shader and wireframe_shader_geo:
                        # Wireframe-on-shaded with useBackground shader:
                        # meshes become transparent (showing the camera
                        # plate) with wireframe edges drawn on top.
                        original_display = cmds.modelEditor(
                            model_panel, query=True,
                            displayAppearance=True)
                        cmds.modelEditor(
                            model_panel, edit=True,
                            displayAppearance="smoothShaded")
                        original_ct_wos = cmds.modelEditor(
                            model_panel, query=True,
                            wireframeOnShaded=True)
                        cmds.modelEditor(
                            model_panel, edit=True,
                            wireframeOnShaded=True)

                        # Create useBackground shader
                        bg_shader = cmds.shadingNode(
                            "useBackground", asShader=True,
                            name="mme_ctBgShader_mtl")
                        ct_bg_shader_nodes.append(bg_shader)
                        bg_sg = cmds.sets(
                            renderable=True, noSurfaceShader=True,
                            empty=True, name="mme_ctBgShader_SG")
                        ct_bg_shader_nodes.append(bg_sg)
                        cmds.connectAttr(
                            "{}.outColor".format(bg_shader),
                            "{}.surfaceShader".format(bg_sg),
                            force=True)

                        # Collect meshes and save original shading
                        ct_meshes = []
                        wf_geo_list = wireframe_shader_geo or []
                        if isinstance(wf_geo_list, str):
                            wf_geo_list = [wf_geo_list]
                        for geo_node in wf_geo_list:
                            if geo_node and cmds.objExists(geo_node):
                                descendants = cmds.listRelatives(
                                    geo_node, allDescendents=True,
                                    type="mesh", fullPath=True) or []
                                for m in descendants:
                                    try:
                                        if not cmds.getAttr(
                                                m + ".intermediateObject"):
                                            ct_meshes.append(m)
                                    except Exception:
                                        pass
                        ct_transforms = list(set(
                            cmds.listRelatives(
                                ct_meshes, parent=True,
                                fullPath=True) or []
                        )) if ct_meshes else []

                        for mesh in ct_meshes:
                            try:
                                original_ct_shading[mesh] = \
                                    Exporter._shading_assignments(mesh)
                            except Exception:
                                pass

                        # Assign useBackground shader
                        if ct_transforms:
                            cmds.select(ct_transforms, replace=True)
                            cmds.hyperShade(assign=bg_shader)
                            cmds.select(clear=True)
                            # Force VP2/OGS to apply the swap before
                            # playblast starts; otherwise frame 1 can
                            # render with the original shader still
                            # bound, producing a bright shaded pop.
                            try:
                                cmds.ogs(reset=True)
                                cmds.refresh(force=True)
                            except Exception:
                                pass
                    else:
                        # Default camera track mode: pure wireframe display
                        original_display = cmds.modelEditor(
                            model_panel, query=True,
                            displayAppearance=True)
                        if original_display != "wireframe":
                            cmds.modelEditor(
                                model_panel, edit=True,
                                displayAppearance="wireframe")

                    # Anti-aliasing
                    try:
                        original_aa = cmds.getAttr(
                            "hardwareRenderingGlobals.multiSampleEnable")
                        cmds.setAttr(
                            "hardwareRenderingGlobals.multiSampleEnable", True)
                    except Exception:
                        pass
                    try:
                        original_msaa_count = cmds.getAttr(
                            "hardwareRenderingGlobals.multiSampleCount")
                        cmds.setAttr(
                            "hardwareRenderingGlobals.multiSampleCount",
                            16 if msaa_16 else 8)
                    except Exception:
                        pass
                    try:
                        original_smooth_wire = cmds.modelEditor(
                            model_panel, query=True, smoothWireframe=True)
                        cmds.modelEditor(
                            model_panel, edit=True, smoothWireframe=True)
                    except Exception:
                        pass

                    # Ensure geometry types are visible
                    for flag in ("polymeshes", "nurbsSurfaces",
                                 "subdivSurfaces"):
                        try:
                            original_editor_vis[flag] = cmds.modelEditor(
                                model_panel, query=True, **{flag: True})
                            cmds.modelEditor(
                                model_panel, edit=True, **{flag: True})
                        except Exception:
                            pass

                # --- Matchmove overrides ---
                original_layer_vis = {}
                original_layer_playback = {}
                original_isolate_state = False
                original_mm_display = None
                original_mm_wos = None
                original_mm_smooth_wire = None
                original_mm_aa = None
                original_mm_msaa_count = None
                original_mm_motion_blur = None
                original_shading = {}
                checker_nodes = []
                original_display_textures = None
                original_display_lights = None
                original_use_default_mtl = None
                original_image_plane = None
                original_nurbs_curves = None
                original_shadows = None
                mm_meshes = []
                holdout_meshes = []
                holdout_shading = {}
                holdout_vis = {}
                composite_rendered = False
                composite_error = None
                auto_qc_crown = None
                has_crown_pass = False
                has_wireframe_pass = False

                if matchmove_geo and model_panel and not raw_playblast:
                    # 1. Force all display layers visible so nothing is
                    #    hidden by layer overrides during the playblast.
                    for layer in (cmds.ls(type="displayLayer") or []):
                        if layer == "defaultLayer":
                            continue
                        try:
                            original_layer_vis[layer] = cmds.getAttr(
                                layer + ".visibility")
                            cmds.setAttr(layer + ".visibility", True)
                        except Exception:
                            pass
                        try:
                            original_layer_playback[layer] = cmds.getAttr(
                                layer + ".hideOnPlayback")
                            cmds.setAttr(layer + ".hideOnPlayback", False)
                        except Exception:
                            pass

                    # 2. Isolate select  -- show only the animated geo roots,
                    #    the camera, and its image planes.
                    original_isolate_state = cmds.isolateSelect(
                        model_panel, query=True, state=True)
                    original_isolate_members = Exporter._isolate_members(
                        model_panel)
                    cmds.isolateSelect(model_panel, state=True)
                    Exporter._set_isolate_members(model_panel, [])
                    for geo_root in matchmove_geo:
                        cmds.isolateSelect(
                            model_panel, addDagObject=geo_root)
                    # Static geo rides along as a holdout (see 6b below).
                    for geo_root in holdout_geo:
                        try:
                            cmds.isolateSelect(
                                model_panel, addDagObject=geo_root)
                        except Exception:
                            pass
                    # Add the camera and its image planes so the
                    # plate sequence is visible in the background.
                    if camera:
                        try:
                            cmds.isolateSelect(
                                model_panel, addDagObject=camera)
                        except Exception:
                            pass
                        cam_shapes = cmds.listRelatives(
                            camera, shapes=True, type="camera") or []
                        for cs in cam_shapes:
                            img_planes = cmds.listConnections(
                                cs + ".imagePlane",
                                type="imagePlane") or []
                            for ip in img_planes:
                                try:
                                    cmds.isolateSelect(
                                        model_panel, addDagObject=ip)
                                except Exception:
                                    pass

                    # 3. Enable image planes on the viewport
                    original_image_plane = cmds.modelEditor(
                        model_panel, query=True, imagePlane=True)
                    cmds.modelEditor(
                        model_panel, edit=True, imagePlane=True)

                    # 3b. QC spline crown (Face Track only)
                    original_nurbs_curves = cmds.modelEditor(
                        model_panel, query=True, nurbsCurves=True)
                    if face_track_mode and cmds.objExists("QC_head_GRP"):
                        try:
                            cmds.delete("QC_head_GRP")
                        except Exception:
                            pass
                    if face_track_mode:
                        # Create one crown per face mesh.  Each picker
                        # slot may hold a group  -- find the actual
                        # animated mesh transform inside it.  All crowns
                        # are parented under a single QC_head_GRP
                        # container so the downstream render-pass and
                        # visibility logic (which keys off QC_head_GRP)
                        # picks up every crown.
                        #
                        # Evaluate geometry at the frame we are about to
                        # render BEFORE measuring bounding boxes.  A head
                        # whose face-track solve doesn't cover the scene's
                        # current frame reports an empty (inverted) bbox,
                        # which would silently drop its crown.
                        try:
                            cmds.currentTime(int(start_frame), edit=True)
                        except Exception:
                            pass
                        # Resolve the best crown target per face mesh: a
                        # non-intermediate mesh transform with a valid
                        # (non-empty) world bounding box.  A head can carry
                        # more than one mesh, so pick the largest rather
                        # than the first one found.
                        crown_targets = []
                        for face_mesh in matchmove_geo:
                            if not (face_mesh and cmds.objExists(face_mesh)):
                                continue
                            # Resolve to a unique long name so the
                            # per-crown selection below is never ambiguous
                            # (a short/duplicate name would select more
                            # than one node and abort crown creation).
                            long_names = cmds.ls(
                                face_mesh, long=True) or [face_mesh]
                            node = long_names[0]
                            # Gather candidate transforms that carry a
                            # renderable (non-intermediate) mesh shape.
                            candidates = []
                            direct = cmds.listRelatives(
                                node, shapes=True, type="mesh",
                                fullPath=True) or []
                            if any(not cmds.getAttr(s + ".intermediateObject")
                                   for s in direct):
                                candidates.append(node)
                            else:
                                descendants = cmds.listRelatives(
                                    node, allDescendents=True,
                                    type="transform",
                                    fullPath=True) or []
                                for desc in descendants:
                                    dshapes = cmds.listRelatives(
                                        desc, shapes=True, type="mesh",
                                        fullPath=True) or []
                                    if any(not cmds.getAttr(
                                            s + ".intermediateObject")
                                           for s in dshapes):
                                        candidates.append(desc)
                            # Pick the candidate with the largest valid
                            # world bbox (skips empty/inverted boxes).
                            best = None
                            best_span = 1e-4
                            for cand in candidates:
                                try:
                                    bb = cmds.exactWorldBoundingBox(cand)
                                    span = max(bb[3] - bb[0],
                                               bb[5] - bb[2])
                                except Exception:
                                    continue
                                if span > best_span:
                                    best_span = span
                                    best = cand
                            if best:
                                crown_targets.append(best)
                                sys.stderr.write(
                                    LOG_PREFIX + " QC crown target for "
                                    "{} -> {} (bbox span {:.4f})\n".format(
                                        node, best, best_span))
                            else:
                                sys.stderr.write(
                                    LOG_PREFIX + " No valid crown target "
                                    "under {} -- all candidate meshes have "
                                    "an empty bounding box at frame {}\n"
                                    .format(node, int(start_frame)))
                        if crown_targets:
                            # Build each crown in its own try/except so one
                            # bad head can't prevent crowns on the others.
                            container = None
                            made = 0
                            for idx, tgt in enumerate(crown_targets):
                                try:
                                    if container is None:
                                        container = cmds.group(
                                            em=True, name="QC_head_GRP")
                                    cmds.select(tgt, replace=True)
                                    grp, _ = create_qc_crown_from_mesh(
                                        name="QC_headCrown{}".format(
                                            idx + 1))
                                    # Reparent under the container; it
                                    # sits at the world origin (identity),
                                    # so the parent constraint keeps the
                                    # crown locked to its mesh.
                                    cmds.parent(grp, container)
                                    made += 1
                                    sys.stderr.write(
                                        LOG_PREFIX + " QC crown {} created "
                                        "for {}\n".format(idx + 1, tgt))
                                except Exception as e:
                                    sys.stderr.write(
                                        LOG_PREFIX + " QC crown for {} "
                                        "FAILED: {}\n".format(tgt, e))
                            if container and cmds.objExists(container):
                                auto_qc_crown = container
                            cmds.select(clear=True)
                            sys.stderr.write(
                                LOG_PREFIX + " Auto-created QC_head_GRP "
                                "with {}/{} crown(s)\n".format(
                                    made, len(crown_targets)))
                    if (cmds.objExists("QC_head_GRP")
                            and cmds.listRelatives(
                                "QC_head_GRP", allDescendents=True,
                                type="nurbsCurve")):
                        cmds.modelEditor(
                            model_panel, edit=True, nurbsCurves=True)
                        cmds.isolateSelect(
                            model_panel, addDagObject="QC_head_GRP")
                    else:
                        cmds.modelEditor(
                            model_panel, edit=True, nurbsCurves=False)

                    # 4. Smooth shaded, no wireframe overlay
                    original_mm_display = cmds.modelEditor(
                        model_panel, query=True, displayAppearance=True)
                    cmds.modelEditor(
                        model_panel, edit=True,
                        displayAppearance="smoothShaded")
                    original_mm_wos = cmds.modelEditor(
                        model_panel, query=True, wireframeOnShaded=True)
                    cmds.modelEditor(
                        model_panel, edit=True, wireframeOnShaded=False)

                    # 5. Smooth wireframe + MSAA 16 + motion blur
                    try:
                        original_mm_smooth_wire = cmds.modelEditor(
                            model_panel, query=True, smoothWireframe=True)
                        cmds.modelEditor(
                            model_panel, edit=True, smoothWireframe=True)
                    except Exception:
                        pass
                    try:
                        original_mm_aa = cmds.getAttr(
                            "hardwareRenderingGlobals.multiSampleEnable")
                        cmds.setAttr(
                            "hardwareRenderingGlobals.multiSampleEnable", True)
                    except Exception:
                        pass
                    try:
                        original_mm_msaa_count = cmds.getAttr(
                            "hardwareRenderingGlobals.multiSampleCount")
                        cmds.setAttr(
                            "hardwareRenderingGlobals.multiSampleCount",
                            16 if msaa_16 else 8)
                    except Exception:
                        pass
                    try:
                        original_mm_motion_blur = cmds.getAttr(
                            "hardwareRenderingGlobals.motionBlurEnable")
                        cmds.setAttr(
                            "hardwareRenderingGlobals.motionBlurEnable",
                            motion_blur)
                    except Exception:
                        pass

                    # 6. Collect meshes and save original shading
                    try:
                        for geo_root in matchmove_geo:
                            descendants = cmds.listRelatives(
                                geo_root, allDescendents=True,
                                type="mesh", fullPath=True) or []
                            for m in descendants:
                                try:
                                    if not cmds.getAttr(
                                            m + ".intermediateObject"):
                                        mm_meshes.append(m)
                                except Exception:
                                    pass
                        mm_transforms = list(set(
                            cmds.listRelatives(
                                mm_meshes, parent=True,
                                fullPath=True) or []
                        )) if mm_meshes else []

                        sys.stderr.write(
                            LOG_PREFIX + " Composite: {} meshes, "
                            "{} transforms found\n".format(
                                len(mm_meshes), len(mm_transforms)))

                        for mesh in mm_meshes:
                            try:
                                original_shading[mesh] = \
                                    Exporter._shading_assignments(mesh)
                            except Exception:
                                pass

                        # 6b. Holdout geo  -- the Static Geo picks.  A
                        # useBackground shader makes these meshes render as
                        # whatever is behind the viewport (the plate in the
                        # single-pass view, black in the composite passes)
                        # while still writing depth, so set geo in front of
                        # the character cuts it away in BOTH the color and
                        # the matte pass and the plate shows through.  The
                        # per-pass shading swaps below all key off
                        # mm_transforms, so the holdout keeps this shader
                        # for every pass; the finally puts the original
                        # shading engines back.
                        for geo_root in holdout_geo:
                            descendants = cmds.listRelatives(
                                geo_root, allDescendents=True,
                                type="mesh", fullPath=True) or []
                            for m in descendants:
                                try:
                                    if not cmds.getAttr(
                                            m + ".intermediateObject"):
                                        holdout_meshes.append(m)
                                except Exception:
                                    pass
                        if holdout_meshes:
                            holdout_transforms = list(set(
                                cmds.listRelatives(
                                    holdout_meshes, parent=True,
                                    fullPath=True) or []))
                            for mesh in holdout_meshes:
                                try:
                                    holdout_shading[mesh] = \
                                        Exporter._shading_assignments(
                                            mesh)
                                except Exception:
                                    pass
                            holdout_shader = cmds.shadingNode(
                                "useBackground", asShader=True,
                                name="mme_holdout_mtl")
                            checker_nodes.append(holdout_shader)
                            holdout_sg = cmds.sets(
                                renderable=True, noSurfaceShader=True,
                                empty=True, name="mme_holdout_SG")
                            checker_nodes.append(holdout_sg)
                            cmds.connectAttr(
                                "{}.outColor".format(holdout_shader),
                                "{}.surfaceShader".format(holdout_sg),
                                force=True)
                            if holdout_transforms:
                                cmds.select(
                                    holdout_transforms, replace=True)
                                cmds.hyperShade(assign=holdout_shader)
                                cmds.select(clear=True)
                            sys.stderr.write(
                                LOG_PREFIX + " Holdout: useBackground on "
                                "{} mesh(es) under {} static geo "
                                "root(s)\n".format(
                                    len(holdout_meshes), len(holdout_geo)))

                        # Check ffmpeg + composite paths for multi-pass
                        use_composite = (
                            bool(self._find_ffmpeg())
                            and composite_plate_path
                            and composite_color_path
                            and composite_matte_path)
                        if not use_composite:
                            # Only log when composite was expected but
                            # unavailable (not during single-frame preview
                            # where composite paths are intentionally
                            # omitted).
                            if (composite_plate_path or composite_color_path
                                    or composite_matte_path):
                                if not self._find_ffmpeg():
                                    sys.stderr.write(
                                        LOG_PREFIX + " ffmpeg not found  -- falling "
                                        "back to single-pass checker "
                                        "overlay\n")
                                    self.log(
                                        "ffmpeg not found  -- using "
                                        "single-pass checker overlay.")
                                else:
                                    sys.stderr.write(
                                        LOG_PREFIX + " Composite paths incomplete "
                                        " -- falling back to single-pass "
                                        "checker overlay\n")

                        if use_composite:
                            # --- Multi-pass composite mode ---
                            # Save original background colors
                            original_bg = cmds.displayRGBColor(
                                "background", query=True)
                            original_bg_top = cmds.displayRGBColor(
                                "backgroundTop", query=True)
                            original_bg_bottom = cmds.displayRGBColor(
                                "backgroundBottom", query=True)
                            original_gradient = cmds.displayPref(
                                query=True, displayGradient=True)

                            # Disable useDefaultMaterial
                            original_use_default_mtl = cmds.modelEditor(
                                model_panel, query=True,
                                useDefaultMaterial=True)
                            cmds.modelEditor(
                                model_panel, edit=True,
                                useDefaultMaterial=False)

                            # Enable textured display with default light
                            original_display_textures = cmds.modelEditor(
                                model_panel, query=True,
                                displayTextures=True)
                            original_display_lights = cmds.modelEditor(
                                model_panel, query=True,
                                displayLights=True)
                            cmds.modelEditor(
                                model_panel, edit=True,
                                displayTextures=True,
                                displayLights="default")

                            # Create temp directories
                            composite_plate_dir = os.path.dirname(
                                composite_plate_path)
                            composite_color_dir = os.path.dirname(
                                composite_color_path)
                            composite_matte_dir = os.path.dirname(
                                composite_matte_path)
                            for d in (composite_plate_dir,
                                      composite_color_dir,
                                      composite_matte_dir):
                                if not os.path.exists(d):
                                    os.makedirs(d)

                            # --- Pass 1: Plate (background only) ---
                            # HUD is rendered on the plate pass (bottom
                            # layer) so frame/FL text is visible in the
                            # final composite.  Color and matte passes
                            # use showOrnaments=False for clean keying.
                            self._trace("Rendering plate pass...")
                            cmds.modelEditor(
                                model_panel, edit=True,
                                imagePlane=True, polymeshes=False,
                                nurbsSurfaces=False,
                                subdivSurfaces=False,
                                nurbsCurves=False)
                            cmds.refresh(force=True)
                            Exporter._clear_png_sequence(composite_plate_path)
                            cmds.playblast(
                                filename=composite_plate_path,
                                format="image",
                                compression="png",
                                startTime=start_frame,
                                endTime=end_frame,
                                forceOverwrite=True,
                                sequenceTime=False,
                                clearCache=True,
                                viewer=False,
                                showOrnaments=False,
                                framePadding=4,
                                percent=100,
                                quality=100,
                                widthHeight=[pb_width, pb_height],
                            )

                            # --- Pass 2: Solid Color Mesh ---
                            self._trace("Rendering color pass...")
                            # Black background, no gradient
                            cmds.displayRGBColor(
                                "background", 0, 0, 0)
                            cmds.displayRGBColor(
                                "backgroundTop", 0, 0, 0)
                            cmds.displayRGBColor(
                                "backgroundBottom", 0, 0, 0)
                            cmds.displayPref(displayGradient=False)

                            # Flat lighting  -- no viewport shading or
                            # shadows so self-shadowing doesn't affect
                            # the composite.
                            original_shadows = cmds.modelEditor(
                                model_panel, query=True, shadows=True)
                            cmds.modelEditor(
                                model_panel, edit=True,
                                displayLights="flat",
                                shadows=False)

                            cmds.modelEditor(
                                model_panel, edit=True,
                                imagePlane=False, polymeshes=True,
                                nurbsSurfaces=True,
                                subdivSurfaces=True,
                                nurbsCurves=False)

                            # Create solid Lambert
                            solid_lambert = cmds.shadingNode(
                                "lambert", asShader=True,
                                name="mme_solidColor_mtl")
                            checker_nodes.append(solid_lambert)
                            solid_sg = cmds.sets(
                                renderable=True,
                                noSurfaceShader=True,
                                empty=True,
                                name="mme_solidColor_SG")
                            checker_nodes.append(solid_sg)
                            cmds.connectAttr(
                                "{}.outColor".format(solid_lambert),
                                "{}.surfaceShader".format(solid_sg),
                                force=True)
                            chk_color = checker_color or (0.75, 0.75, 0.75)
                            cmds.setAttr(
                                "{}.color".format(solid_lambert),
                                chk_color[0], chk_color[1], chk_color[2],
                                type="double3")
                            cmds.setAttr(
                                "{}.transparency".format(solid_lambert),
                                0, 0, 0, type="double3")

                            if mm_transforms:
                                cmds.select(mm_transforms, replace=True)
                                cmds.hyperShade(assign=solid_lambert)
                                cmds.select(clear=True)

                            cmds.ogs(reset=True)
                            cmds.refresh(force=True)
                            Exporter._clear_png_sequence(composite_color_path)
                            cmds.playblast(
                                filename=composite_color_path,
                                format="image",
                                compression="png",
                                startTime=start_frame,
                                endTime=end_frame,
                                forceOverwrite=True,
                                sequenceTime=False,
                                clearCache=True,
                                viewer=False,
                                showOrnaments=False,
                                framePadding=4,
                                percent=100,
                                quality=100,
                                widthHeight=[pb_width, pb_height],
                            )

                            # Restore shading before pass 3
                            for saved in original_shading.values():
                                Exporter._restore_shading_assignments(
                                    saved)
                            # Delete solid shader
                            for node in (solid_sg, solid_lambert):
                                try:
                                    if cmds.objExists(node):
                                        cmds.delete(node)
                                except Exception:
                                    pass
                            checker_nodes = [
                                n for n in checker_nodes
                                if n not in (solid_lambert, solid_sg)]

                            # --- Pass 3: B&W Checker Matte ---
                            self._trace("Rendering matte pass...")
                            chk_lambert = cmds.shadingNode(
                                "lambert", asShader=True,
                                name="mme_matteCk_mtl")
                            checker_nodes.append(chk_lambert)
                            cmds.setAttr(
                                "{}.transparency".format(chk_lambert),
                                0, 0, 0, type="double3")

                            chk_sg = cmds.sets(
                                renderable=True,
                                noSurfaceShader=True,
                                empty=True,
                                name="mme_matteCk_SG")
                            checker_nodes.append(chk_sg)
                            cmds.connectAttr(
                                "{}.outColor".format(chk_lambert),
                                "{}.surfaceShader".format(chk_sg),
                                force=True)

                            chk_tex = cmds.shadingNode(
                                "checker", asTexture=True,
                                name="mme_matteCk_tex")
                            checker_nodes.append(chk_tex)
                            cmds.setAttr(
                                "{}.color1".format(chk_tex),
                                1, 1, 1, type="double3")
                            cmds.setAttr(
                                "{}.color2".format(chk_tex),
                                0, 0, 0, type="double3")

                            chk_place = cmds.shadingNode(
                                "place2dTexture", asUtility=True,
                                name="mme_matteCk_place")
                            checker_nodes.append(chk_place)
                            repeat = max(1, 33 - checker_scale)
                            cmds.setAttr(
                                "{}.repeatU".format(chk_place), repeat)
                            cmds.setAttr(
                                "{}.repeatV".format(chk_place), repeat)

                            for attr in (
                                "coverage", "translateFrame",
                                "rotateFrame",
                                "mirrorU", "mirrorV", "stagger",
                                "wrapU", "wrapV", "repeatUV",
                                "offset", "rotateUV", "noiseUV",
                                "vertexUvOne", "vertexUvTwo",
                                "vertexUvThree", "vertexCameraOne",
                            ):
                                if (cmds.attributeQuery(
                                        attr, node=chk_place,
                                        exists=True)
                                        and cmds.attributeQuery(
                                            attr, node=chk_tex,
                                            exists=True)):
                                    cmds.connectAttr(
                                        "{}.{}".format(
                                            chk_place, attr),
                                        "{}.{}".format(
                                            chk_tex, attr),
                                        force=True)
                            cmds.connectAttr(
                                "{}.outUV".format(chk_place),
                                "{}.uvCoord".format(chk_tex),
                                force=True)
                            cmds.connectAttr(
                                "{}.outUvFilterSize".format(chk_place),
                                "{}.uvFilterSize".format(chk_tex),
                                force=True)
                            cmds.connectAttr(
                                "{}.outColor".format(chk_tex),
                                "{}.color".format(chk_lambert),
                                force=True)

                            if mm_transforms:
                                cmds.select(mm_transforms, replace=True)
                                cmds.hyperShade(assign=chk_lambert)
                                cmds.select(clear=True)

                            cmds.modelEditor(
                                model_panel, edit=True,
                                nurbsCurves=False)
                            cmds.ogs(reset=True)
                            cmds.refresh(force=True)
                            Exporter._clear_png_sequence(composite_matte_path)
                            cmds.playblast(
                                filename=composite_matte_path,
                                format="image",
                                compression="png",
                                startTime=start_frame,
                                endTime=end_frame,
                                forceOverwrite=True,
                                sequenceTime=False,
                                clearCache=True,
                                viewer=False,
                                showOrnaments=False,
                                framePadding=4,
                                percent=100,
                                quality=100,
                                widthHeight=[pb_width, pb_height],
                            )

                            # --- Pass 4: Crown curves (Face Track only) ---
                            has_crown_pass = False
                            if (face_track_mode
                                    and cmds.objExists("QC_head_GRP")
                                    and cmds.listRelatives(
                                        "QC_head_GRP",
                                        allDescendents=True,
                                        type="nurbsCurve")
                                    and composite_tmp_dir):
                                crown_path = os.path.join(
                                    composite_tmp_dir, "crown",
                                    os.path.basename(
                                        composite_matte_path))
                                crown_dir = os.path.dirname(crown_path)
                                if not os.path.exists(crown_dir):
                                    os.makedirs(crown_dir)
                                self._trace("Rendering crown pass...")
                                # Ensure black background for crown pass
                                cmds.displayRGBColor(
                                    "background", 0, 0, 0)
                                cmds.displayRGBColor(
                                    "backgroundTop", 0, 0, 0)
                                cmds.displayRGBColor(
                                    "backgroundBottom", 0, 0, 0)
                                cmds.displayPref(displayGradient=False)
                                # Re-apply display overrides for curves.
                                # allDescendents so per-mesh crown
                                # sub-groups under QC_head_GRP are reached.
                                kids = cmds.listRelatives(
                                    "QC_head_GRP", allDescendents=True,
                                    type="transform", f=True) or []
                                for k in kids:
                                    _qc_set_curve_display(
                                        k, color_index=17,
                                        line_width=3.0)

                                # Apply useBackground shader to meshes
                                # so they occlude the crown via depth
                                # but render as transparent.
                                crown_bg_shader = cmds.shadingNode(
                                    "useBackground", asShader=True,
                                    name="mme_crownBg_mtl")
                                crown_bg_sg = cmds.sets(
                                    renderable=True,
                                    noSurfaceShader=True,
                                    empty=True,
                                    name="mme_crownBg_SG")
                                # Also deleted by the finally if this pass throws.
                                checker_nodes.extend([crown_bg_shader, crown_bg_sg])
                                cmds.connectAttr(
                                    "{}.outColor".format(
                                        crown_bg_shader),
                                    "{}.surfaceShader".format(
                                        crown_bg_sg),
                                    force=True)
                                crown_orig_shading = {}
                                if mm_transforms:
                                    for mt in mm_transforms:
                                        try:
                                            crown_orig_shading[mt] = \
                                                Exporter._shading_assignments(
                                                    mt)
                                        except Exception:
                                            pass
                                    cmds.select(
                                        mm_transforms, replace=True)
                                    cmds.hyperShade(
                                        assign=crown_bg_shader)
                                    cmds.select(clear=True)

                                cmds.modelEditor(
                                    model_panel, edit=True,
                                    imagePlane=False,
                                    polymeshes=True,
                                    nurbsSurfaces=False,
                                    subdivSurfaces=False,
                                    nurbsCurves=True)
                                # Scrub to start frame so constraints
                                # evaluate before first frame render
                                cmds.currentTime(
                                    int(start_frame), edit=True)
                                cmds.ogs(reset=True)
                                cmds.refresh(force=True)
                                Exporter._clear_png_sequence(crown_path)
                                cmds.playblast(
                                    filename=crown_path,
                                    format="image",
                                    compression="png",
                                    startTime=start_frame,
                                    endTime=end_frame,
                                    forceOverwrite=True,
                                    sequenceTime=False,
                                    clearCache=True,
                                    viewer=False,
                                    showOrnaments=False,
                                    framePadding=4,
                                    percent=100,
                                    quality=100,
                                    widthHeight=[pb_width, pb_height],
                                )
                                has_crown_pass = True

                                # Restore original shading and cleanup
                                for saved in crown_orig_shading.values():
                                    Exporter._restore_shading_assignments(
                                        saved)
                                for node in (crown_bg_sg,
                                             crown_bg_shader):
                                    try:
                                        if cmds.objExists(node):
                                            cmds.delete(node)
                                    except Exception:
                                        pass

                            # --- Pass 5: Wireframe Overlay (matchmove) ---
                            # Front-facing wireframe on the character mesh,
                            # rendered on a black background for screen-
                            # blend compositing in ffmpeg.  useBackground
                            # shader makes surfaces transparent while still
                            # writing depth, so only front-facing wireframe
                            # edges are visible.
                            if (composite_wireframe_overlay
                                    and mm_transforms
                                    and composite_tmp_dir):
                                wf_path = os.path.join(
                                    composite_tmp_dir, "wireframe",
                                    os.path.basename(
                                        composite_matte_path))
                                wf_dir = os.path.dirname(wf_path)
                                if not os.path.exists(wf_dir):
                                    os.makedirs(wf_dir)
                                self._trace("Rendering wireframe pass...")
                                # The holdout geo is a matte, not something
                                # we draw: wireframeOnShaded below would put
                                # its edges into this overlay too, so it is
                                # hidden for this pass.  Nothing renders
                                # after it, so visibility is restored once,
                                # in the finally.
                                for root in holdout_geo:
                                    vis_attr = root + ".visibility"
                                    try:
                                        holdout_vis[vis_attr] = cmds.getAttr(
                                            vis_attr)
                                        cmds.setAttr(vis_attr, False)
                                    except Exception as exc:
                                        sys.stderr.write(
                                            LOG_PREFIX + " Could not hide "
                                            "{} for the wireframe pass: "
                                            "{}\n".format(root, exc))
                                # Ensure black background
                                cmds.displayRGBColor(
                                    "background", 0, 0, 0)
                                cmds.displayRGBColor(
                                    "backgroundTop", 0, 0, 0)
                                cmds.displayRGBColor(
                                    "backgroundBottom", 0, 0, 0)
                                cmds.displayPref(displayGradient=False)

                                # Create useBackground shader
                                wf_bg_shader = cmds.shadingNode(
                                    "useBackground", asShader=True,
                                    name="mme_mmWf_mtl")
                                wf_bg_sg = cmds.sets(
                                    renderable=True,
                                    noSurfaceShader=True,
                                    empty=True,
                                    name="mme_mmWf_SG")
                                # Also deleted by the finally if this pass throws.
                                checker_nodes.extend([wf_bg_shader, wf_bg_sg])
                                cmds.connectAttr(
                                    "{}.outColor".format(wf_bg_shader),
                                    "{}.surfaceShader".format(wf_bg_sg),
                                    force=True)

                                # Save current shading (checker from
                                # matte pass) and apply useBackground
                                wf_orig_shading = {}
                                for mt in mm_transforms:
                                    try:
                                        wf_orig_shading[mt] = \
                                            Exporter._shading_assignments(
                                                mt)
                                    except Exception:
                                        pass
                                cmds.select(
                                    mm_transforms, replace=True)
                                cmds.hyperShade(assign=wf_bg_shader)
                                cmds.select(clear=True)

                                # Enable wireframe-on-shaded so the
                                # useBackground meshes render their
                                # wireframe edges.  The final cleanup
                                # block restores wireframeOnShaded from
                                # original_mm_wos.
                                cmds.modelEditor(
                                    model_panel, edit=True,
                                    wireframeOnShaded=True)

                                cmds.modelEditor(
                                    model_panel, edit=True,
                                    imagePlane=False,
                                    polymeshes=True,
                                    nurbsSurfaces=False,
                                    subdivSurfaces=False,
                                    nurbsCurves=False)
                                cmds.ogs(reset=True)
                                cmds.refresh(force=True)
                                Exporter._clear_png_sequence(wf_path)
                                cmds.playblast(
                                    filename=wf_path,
                                    format="image",
                                    compression="png",
                                    startTime=start_frame,
                                    endTime=end_frame,
                                    forceOverwrite=True,
                                    sequenceTime=False,
                                    clearCache=True,
                                    viewer=False,
                                    showOrnaments=False,
                                    framePadding=4,
                                    percent=100,
                                    quality=100,
                                    widthHeight=[pb_width, pb_height],
                                )
                                has_wireframe_pass = True

                                # Restore shading and delete shader
                                for saved in wf_orig_shading.values():
                                    Exporter._restore_shading_assignments(
                                        saved)
                                for node in (wf_bg_sg, wf_bg_shader):
                                    try:
                                        if cmds.objExists(node):
                                            cmds.delete(node)
                                    except Exception:
                                        pass

                            # Restore background
                            cmds.displayRGBColor(
                                "background", *original_bg)
                            cmds.displayRGBColor(
                                "backgroundTop", *original_bg_top)
                            cmds.displayRGBColor(
                                "backgroundBottom", *original_bg_bottom)
                            cmds.displayPref(
                                displayGradient=original_gradient)
                            original_bg = None
                            original_bg_top = None
                            original_bg_bottom = None
                            original_gradient = None

                            # Restore polymesh visibility for cleanup
                            cmds.modelEditor(
                                model_panel, edit=True,
                                imagePlane=True, polymeshes=True,
                                nurbsSurfaces=True,
                                subdivSurfaces=True)

                            # Flag that composite renders are done;
                            # the playblast section below will composite
                            composite_rendered = True

                        else:
                            # --- Fallback: single-pass checker overlay ---
                            composite_rendered = False

                            chk_lambert = cmds.shadingNode(
                                "lambert", asShader=True,
                                name="mme_uvChecker_mtl")
                            checker_nodes.append(chk_lambert)
                            transp = 1.0 - (checker_opacity / 100.0)
                            cmds.setAttr(
                                "{}.transparency".format(chk_lambert),
                                transp, transp, transp, type="double3")

                            chk_sg = cmds.sets(
                                renderable=True,
                                noSurfaceShader=True,
                                empty=True,
                                name="mme_uvChecker_SG")
                            checker_nodes.append(chk_sg)
                            cmds.connectAttr(
                                "{}.outColor".format(chk_lambert),
                                "{}.surfaceShader".format(chk_sg),
                                force=True)

                            chk_color = checker_color or (0.75, 0.75, 0.75)
                            chk_color2 = (
                                chk_color[0] * 0.33,
                                chk_color[1] * 0.33,
                                chk_color[2] * 0.33,
                            )
                            chk_tex = cmds.shadingNode(
                                "checker", asTexture=True,
                                name="mme_uvChecker_tex")
                            checker_nodes.append(chk_tex)
                            cmds.setAttr(
                                "{}.color1".format(chk_tex),
                                chk_color[0], chk_color[1], chk_color[2],
                                type="double3")
                            cmds.setAttr(
                                "{}.color2".format(chk_tex),
                                chk_color2[0], chk_color2[1],
                                chk_color2[2],
                                type="double3")

                            chk_place = cmds.shadingNode(
                                "place2dTexture", asUtility=True,
                                name="mme_uvChecker_place")
                            checker_nodes.append(chk_place)
                            repeat = max(1, 33 - checker_scale)
                            cmds.setAttr(
                                "{}.repeatU".format(chk_place), repeat)
                            cmds.setAttr(
                                "{}.repeatV".format(chk_place), repeat)

                            for attr in (
                                "coverage", "translateFrame",
                                "rotateFrame",
                                "mirrorU", "mirrorV", "stagger",
                                "wrapU", "wrapV", "repeatUV",
                                "offset", "rotateUV", "noiseUV",
                                "vertexUvOne", "vertexUvTwo",
                                "vertexUvThree", "vertexCameraOne",
                            ):
                                if (cmds.attributeQuery(
                                        attr, node=chk_place,
                                        exists=True)
                                        and cmds.attributeQuery(
                                            attr, node=chk_tex,
                                            exists=True)):
                                    cmds.connectAttr(
                                        "{}.{}".format(
                                            chk_place, attr),
                                        "{}.{}".format(
                                            chk_tex, attr),
                                        force=True)
                            cmds.connectAttr(
                                "{}.outUV".format(chk_place),
                                "{}.uvCoord".format(chk_tex),
                                force=True)
                            cmds.connectAttr(
                                "{}.outUvFilterSize".format(chk_place),
                                "{}.uvFilterSize".format(chk_tex),
                                force=True)
                            cmds.connectAttr(
                                "{}.outColor".format(chk_tex),
                                "{}.color".format(chk_lambert),
                                force=True)

                            if mm_transforms:
                                cmds.select(mm_transforms, replace=True)
                                cmds.hyperShade(assign=chk_lambert)
                                cmds.select(clear=True)

                            original_use_default_mtl = cmds.modelEditor(
                                model_panel, query=True,
                                useDefaultMaterial=True)
                            cmds.modelEditor(
                                model_panel, edit=True,
                                useDefaultMaterial=False)

                            original_display_textures = cmds.modelEditor(
                                model_panel, query=True,
                                displayTextures=True)
                            original_display_lights = cmds.modelEditor(
                                model_panel, query=True,
                                displayLights=True)
                            cmds.modelEditor(
                                model_panel, edit=True,
                                displayTextures=True,
                                displayLights="default")

                            cmds.ogs(reset=True)
                            cmds.currentTime(
                                cmds.currentTime(query=True))
                            cmds.refresh(force=True)

                    except Exception as exc:
                        self._log_error("MM/FT Checker", exc)
                        composite_error = exc

                # --- Flat lighting (all playblast paths) ---
                # Skip if the composite path already saved/set displayLights
                # (original_display_lights is not None), to avoid overwriting
                # the correct saved value.
                original_flat_lighting = None
                if (not raw_playblast and model_panel
                        and original_display_lights is None):
                    try:
                        original_flat_lighting = cmds.modelEditor(
                            model_panel, query=True, displayLights=True)
                        cmds.modelEditor(
                            model_panel, edit=True, displayLights="flat")
                    except Exception:
                        pass

                # Ensure the model panel we configured is the active
                # viewport  -- playblast renders from the focused panel.
                if model_panel:
                    cmds.setFocus(model_panel)

                # A composite pass that threw left the viewport in its
                # pass state (no plate, black background, checker
                # shading); rendering now would ship that movie as a
                # success. Fail instead; the finally below restores.
                if composite_error is not None:
                    raise RuntimeError(
                        "QC composite pass failed: {}".format(
                            composite_error))

                cmds.refresh(force=True)

                if composite_rendered:
                    # Multi-pass composite: 3 passes already rendered,
                    # now composite them via ffmpeg.
                    plate_dir = os.path.dirname(
                        composite_plate_path)
                    plate_base = os.path.basename(
                        composite_plate_path)
                    color_dir = os.path.dirname(
                        composite_color_path)
                    color_base = os.path.basename(
                        composite_color_path)
                    matte_dir = os.path.dirname(
                        composite_matte_path)
                    matte_base = os.path.basename(
                        composite_matte_path)
                    opacity_01 = checker_opacity / 100.0

                    c_crown_dir = None
                    c_crown_base = None
                    if has_crown_pass:
                        c_crown_dir = os.path.join(
                            composite_tmp_dir, "crown")
                        c_crown_base = os.path.basename(
                            composite_matte_path)

                    c_wf_dir = None
                    c_wf_base = None
                    if has_wireframe_pass:
                        c_wf_dir = os.path.join(
                            composite_tmp_dir, "wireframe")
                        c_wf_base = os.path.basename(
                            composite_matte_path)

                    if png_mode:
                        # Composite to PNG sequence
                        out_dir = os.path.dirname(file_path)
                        if not os.path.exists(out_dir):
                            os.makedirs(out_dir)
                        encode_ok = self._encode_composite(
                            plate_dir, plate_base,
                            color_dir, color_base,
                            matte_dir, matte_base,
                            start_frame, out_dir,
                            opacity=opacity_01,
                            png_output=True,
                            show_hud=show_hud,
                            focal_lengths=hud_focal_lengths,
                            resolution=hud_resolution,
                            crown_dir=c_crown_dir,
                            crown_base=c_crown_base,
                            wireframe_dir=c_wf_dir,
                            wireframe_base=c_wf_base,
                            wireframe_opacity=composite_wireframe_opacity,
                            wireframe_color=composite_wireframe_color,
                            plate_name=hud_plate_name,
                            rig_lines=hud_rig_lines)
                    elif mp4_mode:
                        encode_ok = self._encode_composite(
                            plate_dir, plate_base,
                            color_dir, color_base,
                            matte_dir, matte_base,
                            start_frame, mp4_output,
                            opacity=opacity_01,
                            show_hud=show_hud,
                            focal_lengths=hud_focal_lengths,
                            resolution=hud_resolution,
                            crown_dir=c_crown_dir,
                            crown_base=c_crown_base,
                            wireframe_dir=c_wf_dir,
                            wireframe_base=c_wf_base,
                            wireframe_opacity=composite_wireframe_opacity,
                            wireframe_color=composite_wireframe_color,
                            plate_name=hud_plate_name,
                            rig_lines=hud_rig_lines)
                    else:
                        # Composite output  -- use .mp4 on macOS for
                        # reliable ffmpeg encoding; .mov on Windows.
                        composite_out = file_path
                        if sys.platform == "darwin":
                            composite_out = os.path.splitext(
                                file_path)[0] + ".mp4"
                        encode_ok = self._encode_composite(
                            plate_dir, plate_base,
                            color_dir, color_base,
                            matte_dir, matte_base,
                            start_frame, composite_out,
                            opacity=opacity_01,
                            show_hud=show_hud,
                            focal_lengths=hud_focal_lengths,
                            resolution=hud_resolution,
                            crown_dir=c_crown_dir,
                            crown_base=c_crown_base,
                            wireframe_dir=c_wf_dir,
                            wireframe_base=c_wf_base,
                            wireframe_opacity=composite_wireframe_opacity,
                            wireframe_color=composite_wireframe_color,
                            plate_name=hud_plate_name,
                            rig_lines=hud_rig_lines)

                    if encode_ok:
                        # Cleanup composite temp dirs
                        if composite_tmp_dir:
                            self._cleanup_temp_pngs(
                                composite_tmp_dir)
                        # Also remove the mp4 temp dir if it was
                        # created empty by the caller
                        if mp4_mode and mp4_output:
                            mp4_tmp = os.path.dirname(file_path)
                            self._cleanup_temp_pngs(mp4_tmp)
                    else:
                        self.log(
                            "Composite failed  -- temp PNGs kept.")
                    return encode_ok
                else:
                    # Camera Track: render to temp PNGs, then
                    # encode via ffmpeg with HUD metadata overlay.
                    import tempfile as _tf
                    ct_tmp = _tf.mkdtemp(prefix="ExportGenie_ct_")
                    ct_tmp_base = "ct_tmp_frame"
                    ct_tmp_file = os.path.join(ct_tmp, ct_tmp_base)
                    # VP2 allocates its offscreen MSAA buffer at the
                    # playblast resolution lazily, on the first frame
                    # of the first playblast at that size. Wireframe
                    # edges on that uninitialised frame come back
                    # aliased and visibly heavier (the "frame 1 is
                    # brighter" report). Run a one-frame throwaway
                    # playblast at the same widthHeight first so the
                    # real capture inherits a warmed buffer.
                    warmup_dir = _tf.mkdtemp(
                        prefix="ExportGenie_ct_warmup_")
                    try:
                        cmds.playblast(
                            filename=os.path.join(
                                warmup_dir, "warmup"),
                            format="image",
                            compression="png",
                            startTime=start_frame,
                            endTime=start_frame,
                            forceOverwrite=True,
                            sequenceTime=False,
                            clearCache=True,
                            viewer=False,
                            showOrnaments=False,
                            framePadding=4,
                            percent=100,
                            quality=100,
                            widthHeight=[pb_width, pb_height],
                        )
                    except Exception as exc:
                        sys.stderr.write(
                            LOG_PREFIX + " CT warmup playblast "
                            "failed: {}\n".format(exc))
                    finally:
                        self._cleanup_temp_pngs(warmup_dir)
                    self._trace("Rendering...")
                    try:
                        cmds.playblast(
                            filename=ct_tmp_file,
                            format="image",
                            compression="png",
                            startTime=start_frame,
                            endTime=end_frame,
                            forceOverwrite=True,
                            sequenceTime=False,
                            clearCache=True,
                            viewer=False,
                            showOrnaments=False,
                            framePadding=4,
                            percent=100,
                            quality=100,
                            widthHeight=[pb_width, pb_height],
                        )
                    except BaseException:
                        # Nothing else cleans this temp folder up.
                        self._cleanup_temp_pngs(ct_tmp)
                        raise
                    if mp4_mode:
                        encode_ok = self._encode_mp4(
                            ct_tmp, ct_tmp_base, start_frame,
                            mp4_output,
                            show_hud=show_hud,
                            focal_lengths=hud_focal_lengths,
                            resolution=hud_resolution,
                            plate_name=hud_plate_name,
                            rig_lines=hud_rig_lines)
                    elif png_mode:
                        # Burn HUD into PNG sequence via ffmpeg
                        out_dir = os.path.dirname(file_path)
                        if not os.path.exists(out_dir):
                            os.makedirs(out_dir)
                        out_base = os.path.basename(file_path)
                        out_pattern = os.path.join(
                            out_dir,
                            out_base + ".%04d.png")
                        hud_filters = None
                        if show_hud and self._has_drawtext():
                            hud_f = self._build_hud_drawtext(
                                start_frame, hud_focal_lengths,
                                resolution=hud_resolution,
                                plate_name=hud_plate_name,
                                rig_lines=hud_rig_lines)
                            hud_filters = hud_f.replace(
                                "[pre_hud]", "").replace(
                                "[out]", "")
                        ffmpeg_path = self._find_ffmpeg()
                        if ffmpeg_path and hud_filters:
                            in_pattern = os.path.join(
                                ct_tmp,
                                ct_tmp_base + ".%04d.png")
                            cmd = [
                                ffmpeg_path, "-y",
                                "-framerate", str(self._get_fps()),
                                "-start_number",
                                str(int(start_frame)),
                                "-i", in_pattern,
                            ]
                            if sys.platform == "win32":
                                import tempfile as _tf2
                                fd, sp = _tf2.mkstemp(
                                    suffix=".txt",
                                    prefix="ffmpeg_vf_")
                                try:
                                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                                        fh.write(hud_filters)
                                    cmd.extend([
                                        "-filter_script:v", sp])
                                    cmd.extend([
                                        "-start_number",
                                        str(int(start_frame)),
                                        out_pattern])
                                    subprocess.run(
                                        cmd,
                                        stdin=subprocess.DEVNULL,
                                        capture_output=True,
                                        text=True,
                                        timeout=self._encode_timeout(
                                            end_frame - start_frame + 1),
                                        creationflags=getattr(
                                            subprocess,
                                            "CREATE_NO_WINDOW",
                                            0))
                                finally:
                                    try:
                                        os.remove(sp)
                                    except Exception:
                                        pass
                            else:
                                cmd.extend(["-vf", hud_filters])
                                cmd.extend([
                                    "-start_number",
                                    str(int(start_frame)),
                                    out_pattern])
                                subprocess.run(
                                    cmd,
                                    stdin=subprocess.DEVNULL,
                                    capture_output=True,
                                    text=True,
                                    timeout=self._encode_timeout(
                                        end_frame - start_frame + 1),
                                    creationflags=getattr(
                                        subprocess,
                                        "CREATE_NO_WINDOW", 0))
                            encode_ok = True
                        else:
                            # No ffmpeg or no HUD  -- just copy PNGs
                            import shutil
                            out_dir2 = os.path.dirname(file_path)
                            if not os.path.exists(out_dir2):
                                os.makedirs(out_dir2)
                            for f in sorted(os.listdir(ct_tmp)):
                                if f.endswith(".png"):
                                    src = os.path.join(ct_tmp, f)
                                    dst_name = f.replace(
                                        ct_tmp_base,
                                        os.path.basename(file_path))
                                    dst = os.path.join(
                                        out_dir2, dst_name)
                                    # move: same-filesystem rename
                                    # instead of rewriting every byte
                                    # (sources are deleted afterwards
                                    # anyway)
                                    shutil.move(src, dst)
                            encode_ok = True
                    else:
                        # .mov / default  -- encode to mp4 via ffmpeg
                        ct_output = file_path
                        if sys.platform == "darwin":
                            ct_output = os.path.splitext(
                                file_path)[0] + ".mp4"
                        encode_ok = self._encode_mp4(
                            ct_tmp, ct_tmp_base, start_frame,
                            ct_output,
                            show_hud=show_hud,
                            focal_lengths=hud_focal_lengths,
                            resolution=hud_resolution,
                            plate_name=hud_plate_name,
                            rig_lines=hud_rig_lines)
                    if encode_ok:
                        self._cleanup_temp_pngs(ct_tmp)
                        # Camera Track routes through a system
                        # tempdir, but the orchestrator still
                        # pre-creates _tmp_mp4 next to the final
                        # .mp4. If it's empty, remove it.
                        if mp4_mode and file_path:
                            mp4_tmp = os.path.dirname(file_path)
                            try:
                                if (os.path.isdir(mp4_tmp)
                                        and not os.listdir(mp4_tmp)):
                                    os.rmdir(mp4_tmp)
                            except Exception:
                                pass
                    else:
                        self.log(
                            "Encode failed  -- temp PNGs kept at "
                            "{}".format(ct_tmp))
                return encode_ok
            finally:
                # --- Restore Camera Track overrides ---
                for flag, val in original_editor_vis.items():
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True, **{flag: val})
                    except Exception:
                        pass
                if original_aa is not None:
                    try:
                        cmds.setAttr(
                            "hardwareRenderingGlobals.multiSampleEnable",
                            original_aa)
                    except Exception:
                        pass
                if original_msaa_count is not None:
                    try:
                        cmds.setAttr(
                            "hardwareRenderingGlobals.multiSampleCount",
                            original_msaa_count)
                    except Exception:
                        pass
                if original_smooth_wire is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            smoothWireframe=original_smooth_wire)
                    except Exception:
                        pass
                if original_display is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            displayAppearance=original_display)
                    except Exception:
                        pass
                if original_ct_wos is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            wireframeOnShaded=original_ct_wos)
                    except Exception:
                        pass
                # Restore useBackground shader assignments
                for saved in original_ct_shading.values():
                    Exporter._restore_shading_assignments(saved)
                for node in ct_bg_shader_nodes:
                    try:
                        if cmds.objExists(node):
                            cmds.delete(node)
                    except Exception:
                        pass

                # --- Restore Matchmove overrides ---
                # Restore shading before deleting checker nodes
                for saved in original_shading.values():
                    Exporter._restore_shading_assignments(saved)
                # Holdout geo: its own shading engines and the
                # visibility the wireframe pass switched off.
                for saved in holdout_shading.values():
                    Exporter._restore_shading_assignments(saved)
                for vis_attr, val in holdout_vis.items():
                    try:
                        cmds.setAttr(vis_attr, val)
                    except Exception:
                        pass
                if original_display_textures is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            displayTextures=original_display_textures)
                    except Exception:
                        pass
                if original_display_lights is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            displayLights=original_display_lights)
                    except Exception:
                        pass
                if original_shadows is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            shadows=original_shadows)
                    except Exception:
                        pass
                if original_use_default_mtl is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            useDefaultMaterial=original_use_default_mtl)
                    except Exception:
                        pass
                if original_image_plane is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            imagePlane=original_image_plane)
                    except Exception:
                        pass
                if original_nurbs_curves is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            nurbsCurves=original_nurbs_curves)
                    except Exception:
                        pass
                # Delete auto-created QC crown
                if auto_qc_crown and cmds.objExists(auto_qc_crown):
                    try:
                        cmds.delete(auto_qc_crown)
                    except Exception:
                        pass
                for node in checker_nodes:
                    try:
                        if cmds.objExists(node):
                            cmds.delete(node)
                    except Exception:
                        pass
                # Restore display appearance
                if original_mm_display is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            displayAppearance=original_mm_display)
                    except Exception:
                        pass
                if original_mm_wos is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            wireframeOnShaded=original_mm_wos)
                    except Exception:
                        pass
                if original_mm_smooth_wire is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            smoothWireframe=original_mm_smooth_wire)
                    except Exception:
                        pass
                if original_mm_aa is not None:
                    try:
                        cmds.setAttr(
                            "hardwareRenderingGlobals.multiSampleEnable",
                            original_mm_aa)
                    except Exception:
                        pass
                if original_mm_msaa_count is not None:
                    try:
                        cmds.setAttr(
                            "hardwareRenderingGlobals.multiSampleCount",
                            original_mm_msaa_count)
                    except Exception:
                        pass
                if original_mm_motion_blur is not None:
                    try:
                        cmds.setAttr(
                            "hardwareRenderingGlobals.motionBlurEnable",
                            original_mm_motion_blur)
                    except Exception:
                        pass
                # Restore isolate select: the artist's own members, then
                # their on/off state.
                if model_panel:
                    if original_isolate_members is not None:
                        Exporter._set_isolate_members(
                            model_panel, original_isolate_members)
                    try:
                        cmds.isolateSelect(
                            model_panel,
                            state=original_isolate_state)
                    except Exception:
                        pass
                # Restore display layer visibility and playback
                for layer, val in original_layer_vis.items():
                    try:
                        if cmds.objExists(layer):
                            cmds.setAttr(
                                layer + ".visibility", val)
                    except Exception:
                        pass
                for layer, val in original_layer_playback.items():
                    try:
                        if cmds.objExists(layer):
                            cmds.setAttr(
                                layer + ".hideOnPlayback", val)
                    except Exception:
                        pass

                # --- Shared restores ---
                # Restore lighting mode
                if original_flat_lighting is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            displayLights=original_flat_lighting)
                    except Exception:
                        pass
                # Restore backface culling
                for mesh, val in original_culling.items():
                    try:
                        if cmds.objExists(mesh):
                            cmds.setAttr(mesh + ".backfaceCulling", val)
                    except Exception:
                        pass
                if (original_pan_zoom is not None
                        or original_far_clip is not None) and camera:
                    cam_shapes = cmds.listRelatives(
                        camera, shapes=True, type="camera") or []
                    if cam_shapes:
                        if original_pan_zoom is not None:
                            try:
                                cmds.setAttr(
                                    cam_shapes[0] + ".panZoomEnabled",
                                    original_pan_zoom)
                            except Exception:
                                pass
                        if original_far_clip is not None:
                            try:
                                cmds.setAttr(
                                    cam_shapes[0] + ".farClipPlane",
                                    original_far_clip)
                            except Exception:
                                pass
                if original_grid is not None and model_panel:
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True,
                            grid=original_grid)
                    except Exception:
                        pass
                if original_cam and model_panel:
                    try:
                        cmds.lookThru(model_panel, original_cam)
                    except Exception:
                        pass
                if original_sel:
                    try:
                        cmds.select(original_sel, replace=True)
                    except Exception:
                        pass
                # --- HUD overlay cleanup ---
                for hud_name in hud_names_to_remove:
                    try:
                        if cmds.headsUpDisplay(hud_name, exists=True):
                            cmds.headsUpDisplay(hud_name, remove=True)
                    except Exception:
                        pass
                for hud_name, was_visible in original_hud_vis.items():
                    try:
                        if cmds.headsUpDisplay(hud_name, exists=True):
                            cmds.headsUpDisplay(
                                hud_name, edit=True,
                                visible=was_visible)
                    except Exception:
                        pass
                # Restore VP2.0 font settings
                if original_font_mode is not None:
                    try:
                        kwargs = {
                            "fontSettingMode": original_font_mode}
                        if original_font_size is not None:
                            kwargs["defaultFontSize"] = (
                                original_font_size)
                        cmds.displayPref(**kwargs)
                    except Exception:
                        pass
                # Playblast colour management is intentionally NOT
                # restored  -- the Raw (sRGB) setting persists in the
                # scene file per user preference.
        except Exception as e:
            self._log_error("Playblast", e)
            return False
        finally:
            # Failsafe: restore the viewport background prefs if a
            # mid-composite exception skipped the in-line restore.
            try:
                if original_bg is not None:
                    cmds.displayRGBColor("background", *original_bg)
                if original_bg_top is not None:
                    cmds.displayRGBColor(
                        "backgroundTop", *original_bg_top)
                if original_bg_bottom is not None:
                    cmds.displayRGBColor(
                        "backgroundBottom", *original_bg_bottom)
                if original_gradient is not None:
                    cmds.displayPref(
                        displayGradient=original_gradient)
            except Exception:
                pass
            Exporter._restore_qc_background(qc_bg_saved)

    # --- Witness Camera (Camera Track + Matchmove QC) ---

    @staticmethod
    def _camera_world_scale(camera, frame=None):
        """Accumulated WORLD scale of a camera, as (sx, sy, sz).

        Read from the worldMatrix basis-vector lengths, so this includes
        any scale inherited from a parent group -- see
        ``_camera_scale_text`` for why that is reported separately from
        the camera's own scale rather than merged with it.

        Basis lengths are unsigned, so an inherited mirror (-1) reads as
        1.0 here and is NOT detected; a local mirror is, via
        ``_camera_local_scale``.

        Returns None if the matrix can't be read.
        """
        try:
            if frame is None:
                m = cmds.getAttr(camera + ".worldMatrix")
            else:
                m = cmds.getAttr(camera + ".worldMatrix", time=frame)
        except Exception:
            return None
        if not m:
            return None
        if isinstance(m[0], (list, tuple)):
            m = m[0]
        rows = ((m[0], m[1], m[2]), (m[4], m[5], m[6]), (m[8], m[9], m[10]))
        return tuple(math.sqrt(sum(c * c for c in r)) for r in rows)

    @staticmethod
    def _camera_local_scale(camera):
        """The camera transform's OWN scale attrs, as (sx, sy, sz).

        Returns None if they can't be read. Unlike the world scale this
        reads signed values, so a mirrored (-1) camera is still caught.
        """
        try:
            s = cmds.getAttr(camera + ".scale")
        except Exception:
            return None
        if not s:
            return None
        if isinstance(s[0], (list, tuple)):
            s = s[0]
        return tuple(s[:3])

    @staticmethod
    def _camera_scale_text(camera, frame=None,
                           tol=CAMERA_SCALE_TOLERANCE):
        """Burn-in text for a scaled camera, or None when it is unscaled.

        Local and inherited scale are reported SEPARATELY, because they
        are different mistakes with different fixes. A camera parented
        under a scaled group has its own scale attrs still reading
        1,1,1 -- nobody touched the camera -- so labelling that "CAM
        SCALE" would send the artist to fix the wrong node. Local scale
        wins the label when both are off, since that is the one the
        artist set directly.

        None (the common case) means nothing is drawn at all -- the warning
        only ever appears when there is something to warn about.
        """
        def fmt(label, scale):
            if (abs(scale[0] - scale[1]) <= tol
                    and abs(scale[0] - scale[2]) <= tol):
                return "{} {:.3f}".format(label, scale[0])
            return "{} {:.3f} {:.3f} {:.3f}".format(label, *scale)

        local = Exporter._camera_local_scale(camera)
        if local is not None and any(abs(s - 1.0) > tol for s in local):
            return fmt("CAM SCALE", local)
        world = Exporter._camera_world_scale(camera, frame)
        if world is not None and any(abs(s - 1.0) > tol for s in world):
            return fmt("PARENT SCALE", world)
        return None

    @staticmethod
    def _scale_warnings(cameras, frame):
        """Warnings that the scene may not be at real-world scale.

        Checks the linear unit, each GenHuman's world-space height on
        *frame* (its deformed mesh, so a scaled rig control is caught
        too), and any scale on the cameras or their parent groups.
        Warnings only -- a crouching GenHuman or a deliberately
        rescaled solve can trip them legitimately.
        """
        warnings = []
        unit = cmds.currentUnit(query=True, linear=True)
        if unit != SCENE_LINEAR_UNIT:
            warnings.append(
                "Scene linear unit is '{}', not '{}'. Check Preferences "
                "> Settings > Working Units.".format(
                    unit, SCENE_LINEAR_UNIT))

        meshes = cmds.ls(GENHUMAN_MESH_NAME, recursive=True,
                         type="transform", long=True) or []
        if not meshes:
            warnings.append(
                "No {} found in the scene, so real-world scale could "
                "not be checked. Add a GenHuman as a scale "
                "reference.".format(GENHUMAN_MESH_NAME))
        else:
            cm_per_unit = {
                'mm': 0.1, 'cm': 1.0, 'in': 2.54,
                'ft': 30.48, 'yd': 91.44, 'm': 100.0, 'km': 100000.0,
            }.get(unit, 1.0)
            lo, hi = GENHUMAN_HEIGHT_RANGE_CM
            prev = cmds.currentTime(query=True)
            try:
                cmds.currentTime(frame, update=True)
                for mesh in meshes:
                    # Live shapes only: a skinned mesh keeps its
                    # undeformed Orig shape as an intermediate object,
                    # and a plain bounding box of the transform counts
                    # it, hiding any scale applied through the joints.
                    shapes = cmds.listRelatives(
                        mesh, shapes=True, noIntermediate=True,
                        fullPath=True) or []
                    if not shapes:
                        continue
                    bb = cmds.exactWorldBoundingBox(shapes)
                    height = (bb[4] - bb[1]) * cm_per_unit
                    if not lo <= height <= hi:
                        warnings.append(
                            "GenHuman '{}' is {:.0f} cm tall on frame "
                            "{} (expected {:.0f}-{:.0f} cm). The rig "
                            "or the track may be scaled.".format(
                                mesh.rsplit("|", 1)[-1], height,
                                int(frame), lo, hi))
            finally:
                cmds.currentTime(prev, update=True)

        for cam in cameras:
            if not cam or not cmds.objExists(cam):
                continue
            text = Exporter._camera_scale_text(cam, frame)
            if text:
                warnings.append(
                    "Camera '{}' is scaled ({}). The track may have "
                    "been rescaled to fit.".format(
                        cam.rsplit("|", 1)[-1], text))
        return warnings

    @staticmethod
    def _resolution_warnings(camera, stmap_undistort, stmap_redistort,
                             raw_plate):
        """Warnings that the back plate, STMaps and raw plate sizes do
        not belong together.

        The undistort STMap is the undistorted plate's size, so the
        camera's image plane should match it exactly. Every size should
        also be within lens overscan of the raw plate (or of the
        redistort STMap when no raw plate is set): a 2x gap means an HD
        proxy got mixed with a 4K master.
        """
        sizes = []
        ip = Exporter._get_image_plane_resolution(camera, default=None)
        if ip:
            sizes.append(("Image plane", ip))
        for label, path in (("Undistort STMap", stmap_undistort),
                            ("Redistort STMap", stmap_redistort),
                            ("Raw plate", raw_plate)):
            res = (Exporter._get_image_resolution(path)
                   if path and os.path.isfile(path) else None)
            if res:
                sizes.append((label, res))
        found = dict(sizes)
        listing = "\n".join(
            "  {}: {}x{}".format(label, w, h) for label, (w, h) in sizes)

        warnings = []
        ud = found.get("Undistort STMap")
        if ip and ud and tuple(ip) != tuple(ud):
            warnings.append(
                "The image plane on '{}' is {}x{} but the undistort "
                "STMap is {}x{}. The back plate should be the undistorted "
                "plate at the STMap's size.\n{}".format(
                    camera.rsplit("|", 1)[-1], ip[0], ip[1],
                    ud[0], ud[1], listing))

        ref = found.get("Raw plate") or found.get("Redistort STMap")
        if ref:
            off = [label for label, (w, h) in sizes
                   if not 0.95 <= float(w) / ref[0] <= 1.25]
            if off:
                warnings.append(
                    "Resolution mismatch: {} {} not at the same scale as the "
                    "{} (for example HD next to 4K). Check that everything "
                    "comes from the same master plate.\n{}".format(
                        ", ".join(off), "is" if len(off) == 1 else "are",
                        "raw plate" if found.get("Raw plate")
                        else "redistort STMap", listing))
        return warnings

    @staticmethod
    def _scene_cameras():
        """Transforms of every non-default camera in the scene.

        Maya's startup cameras (persp/top/front/side and any orthographic)
        are skipped -- they are never the shot camera and are always
        present, so reporting them would bury the real ones.
        """
        out = []
        for shp in cmds.ls(type="camera", long=True) or []:
            try:
                if cmds.camera(shp, query=True, startupCamera=True):
                    continue
                if cmds.getAttr(shp + ".orthographic"):
                    continue
            except Exception:
                pass
            xform = shp.rsplit("|", 1)[0]
            if xform and xform not in out:
                out.append(xform)
        return out

    @staticmethod
    def _witness_stick_height():
        """Height of the origin measuring stick in the scene's current
        linear unit, so it is always WITNESS_STICK_HEIGHT_FT (a real 6 ft)
        whether the scene is in cm (Maya/Unreal default), inches, metres,
        etc. Falls back to a cm scene if the unit can't be read."""
        cm_per_unit = {
            'mm': 0.1, 'cm': 1.0, 'in': 2.54,
            'ft': 30.48, 'yd': 91.44, 'm': 100.0, 'km': 100000.0,
        }
        try:
            unit = cmds.currentUnit(query=True, linear=True)
        except Exception:
            unit = 'cm'
        cmu = cm_per_unit.get(unit, 1.0)
        return WITNESS_STICK_HEIGHT_FT * 30.48 / cmu

    @staticmethod
    def _witness_framing(camera, start_frame, end_frame, geo_nodes=None,
                         exclude_nodes=None, include_keywords=None,
                         log_fn=None):
        """Work out where to park the locked-off witness camera.

        Exactly 90 degrees around world Y from the tracked camera's
        average aim and dead level with it -- the orientation is fixed.
        The DISTANCE is solved so the pulled-back frame encloses the
        assigned geo, the tracked camera's whole path, and the origin
        measuring stick: the combined world bounds are projected onto the
        witness camera's right / up / forward axes and the standoff is
        taken from the tighter of the horizontal and vertical fields of
        view (plus the frame margins). The solved distance is used as
        is -- nothing tightens it afterwards.

        ``include_keywords``, when given, restricts the geo that drives the
        standoff to shapes whose DAG path names one of the keywords; the
        camera path and measuring stick are always included. Geo excluded
        this way still RENDERS -- it just stops pushing the camera back.

        Returns:
            dict: eye (3-tuple), yaw (degrees about world Y), far_clip,
                cam_shape, standoff (distance from bounds centre to eye,
                used to size the tracked-camera icon proportionally).
        """
        cam_shape = (cmds.listRelatives(
            camera, shapes=True, type="camera") or [None])[0]
        frames = list(range(int(start_frame), int(end_frame) + 1))

        # Drop geo that must never drive the standoff:
        #  - Sky domes: they enclose everything by design, so they would
        #    blow the standoff out (and are hidden from this render anyway).
        #  - Tracking markers ('chisel'/'tracker'): scattered reference geo
        #    that would pull the frame out to the farthest stray marker.
        #
        # The filter runs on the EXPANDED shape list, not on the assigned
        # roots: the bounds walk below reaches every descendant shape, and
        # domes / marker groups almost always sit UNDER an assigned group
        # rather than being assigned themselves. Matching only the root's
        # own name let a nested dome drive the standoff while still being
        # hidden from the render -- an empty-looking, miles-back witness.
        # So every ancestor segment of each shape's DAG path is tested,
        # and the dome / marker sets are seeded scene-wide -- the SAME
        # nodes the render hides, so what is dropped from the standoff and
        # what disappears from the picture can never diverge -- plus any
        # ambiguously named dome the user confirmed.
        exclude_paths = set()
        for n in (list(exclude_nodes or [])
                  + Exporter._find_skydomes()
                  + Exporter._find_tracking_markers()):
            exclude_paths.update(cmds.ls(n, long=True) or [])

        def _is_excluded(path):
            for seg in path.split("|"):
                if not seg:
                    continue
                short = seg.rsplit(":", 1)[-1].lower()
                if any(kw in short for kw in SKYDOME_NAME_KEYWORDS):
                    return True
                if any(kw in short for kw in TRACKING_MARKER_KEYWORDS):
                    return True
            return any(path == p or path.startswith(p + "|")
                       for p in exclude_paths)

        # Optional allow-list (Camera Track): keep only geo whose DAG path
        # names one of the keywords. Tested per path SEGMENT for the same
        # reason as the exclusions above -- the target geo is routinely a
        # child of a generically named assigned group, so matching only the
        # root's own name would drop it and leave nothing to frame.
        def _is_included(path):
            if not include_keywords:
                return True
            for seg in path.split("|"):
                if not seg:
                    continue
                short = seg.rsplit(":", 1)[-1].lower()
                if any(kw in short for kw in include_keywords):
                    return True
            return False

        all_shapes = Exporter._expand_to_renderable_shapes(geo_nodes)
        geo_nodes = [s for s in all_shapes
                     if _is_included(s) and not _is_excluded(s)]
        if log_fn:
            dropped = [s for s in all_shapes if s not in set(geo_nodes)]
            log_fn(
                "Witness framing: {} of {} assigned geo shape(s) drive the "
                "standoff; {} dropped as dome / tracking marker{}: {}".format(
                    len(geo_nodes), len(all_shapes), len(dropped),
                    (" / not matching {}".format(list(include_keywords))
                     if include_keywords else ""),
                    dropped[:20]))
            if include_keywords and not geo_nodes:
                log_fn(
                    "Witness framing: NO assigned geo matched {} -- standoff "
                    "is driven by the camera path and measuring stick "
                    "alone.".format(list(include_keywords)))

        # Sample the tracked camera's aim for the view direction.
        # worldMatrix is read at each time (no timeline scrub).  Only
        # an average is needed, so cap the samples -- each timed read
        # DG-evaluates the camera's whole parent chain.
        aim_stride = max(1, len(frames) // 200)
        aim_frames = frames[::aim_stride]
        if aim_frames[-1] != frames[-1]:
            aim_frames.append(frames[-1])
        aims = []
        for frame in aim_frames:
            m = cmds.getAttr(camera + ".worldMatrix", time=frame)
            if m and isinstance(m[0], (list, tuple)):
                m = m[0]
            # Maya cameras look down their local -Z.
            aims.append((-m[8], -m[9], -m[10]))
        fx = sum(a[0] for a in aims) / len(aims)
        fz = sum(a[2] for a in aims) / len(aims)
        length = math.sqrt(fx * fx + fz * fz)
        if length < 1e-4:
            # Aim is vertical or cancels over the shot; any horizontal
            # direction works -- take world +Z.
            fx, fz = 0.0, 1.0
        else:
            fx, fz = fx / length, fz / length

        # Broadside: rotate the aim +90 degrees about world Y,
        # (x, z) -> (z, -x). The witness looks ALONG this, so its view
        # axis is exactly 90 degrees off and dead level.
        view = (fz, -fx)
        # A camera at yaw 0 looks down -Z, so -sin(yaw) = view.x and
        # -cos(yaw) = view.z.
        yaw = math.degrees(math.atan2(-view[0], -view[1]))

        # Horizontal forward (F) and horizontal right (R); up is world +Y.
        fwd = (view[0], 0.0, view[1])
        right = (view[1], 0.0, -view[0])

        # Combined world extent to frame: the assigned geo, the tracked
        # camera's path, AND the origin measuring stick. The stick is
        # created for the render and does not exist yet at framing time,
        # so its box is taken from the constants (thin, standing on the
        # ground at the origin, ~6 ft tall in the scene's unit). The frame
        # margins in the standoff solve below then hold it off the edge.
        sh = Exporter._witness_stick_height()
        sr = sh * WITNESS_STICK_RADIUS_FRAC
        pts = [(x, y, z)
               for x in (-sr, sr)
               for y in (0.0, sh)
               for z in (-sr, sr)]
        bounds = Exporter._geo_camera_bounds(geo_nodes, camera, frames)
        if bounds:
            x0, y0, z0, x1, y1, z1 = bounds["bbox"]
            pts += [(cx, cy, cz)
                    for cx in (x0, x1)
                    for cy in (y0, y1)
                    for cz in (z0, z1)]
        bb_min = [min(p[i] for p in pts) for i in range(3)]
        bb_max = [max(p[i] for p in pts) for i in range(3)]
        center = tuple((bb_min[i] + bb_max[i]) / 2.0 for i in range(3))
        corners = [(cx, cy, cz)
                   for cx in (bb_min[0], bb_max[0])
                   for cy in (bb_min[1], bb_max[1])
                   for cz in (bb_min[2], bb_max[2])]

        # Half-angles of the witness camera's fixed lens. Film aperture
        # is in inches, focal length in mm. The render is usually wider
        # than the film back, so the true vertical FOV runs tighter than
        # tan_v implies; WITNESS_VERTICAL_MARGIN pads for it (top + bottom).
        tan_h = (WITNESS_FILM_APERTURE[0] * 25.4 * 0.5) / WITNESS_FOCAL_LENGTH
        tan_v = (WITNESS_FILM_APERTURE[1] * 25.4 * 0.5) / WITNESS_FOCAL_LENGTH

        # Solve the standoff d (along -F from centre): a corner at forward
        # offset a_f and lateral / vertical offsets a_r / a_u sits at depth
        # (d + a_f) from the eye, so it fits when |a_r| <= (d + a_f) tan_h
        # and |a_u| <= (d + a_f) tan_v. Take the binding corner per axis.
        d = 0.0
        min_af = 0.0
        for c in corners:
            o = (c[0] - center[0], c[1] - center[1], c[2] - center[2])
            a_r = o[0] * right[0] + o[1] * right[1] + o[2] * right[2]
            a_u = o[1]
            a_f = o[0] * fwd[0] + o[1] * fwd[1] + o[2] * fwd[2]
            min_af = min(min_af, a_f)
            d = max(d,
                    abs(a_r) * WITNESS_FRAME_MARGIN / tan_h - a_f,
                    abs(a_u) * WITNESS_VERTICAL_MARGIN / tan_v - a_f)
        # Keep the eye in front of the nearest corner.
        d = max(d, -min_af + 1.0)

        eye = (center[0] - fwd[0] * d,
               center[1],
               center[2] - fwd[2] * d)

        # Far clip reaches the farthest bounds corner (geo, camera path and
        # the measuring stick are all folded into `corners`).
        far = max(math.sqrt(sum((eye[i] - p[i]) ** 2 for i in range(3)))
                  for p in corners)
        if log_fn:
            log_fn(
                "Witness framing: bounds {} .. {}, standoff {:.1f}.".format(
                    ["{:.1f}".format(v) for v in bb_min],
                    ["{:.1f}".format(v) for v in bb_max], d))
        return {
            "eye": eye,
            "yaw": yaw,
            "far_clip": max(10000.0, far * 1.5),
            "cam_shape": cam_shape,
            "standoff": d,
        }

    def export_witness_playblast(self, output_mp4, tmp_png_file, camera,
                                 start_frame, end_frame,
                                 geo_nodes=None, resolution=None,
                                 hide_domes=None, shot_name=None,
                                 standoff_geo_keywords=None,
                                 auto_place=True):
        """Render the witness QC movie (Camera Track, Matchmove, Face Track).

        A second .mp4 from a locked-off camera set 90 degrees off the
        tracked camera, showing the scene geo, a tall thin origin measuring
        stick, and a large subdivided ground plane at y=0 (all as
        wireframe), plus the tracked camera itself (icon scaled up so it
        reads at distance). No metadata HUD -- only a large frame-number
        counter burned into the lower-right corner, the shot name at the
        top-left, and -- only when the tracked camera or its parent
        carries a non-unit scale -- a red scale warning at the top-right.

        With auto_place False the "qc" camera is neither created nor
        placed: the render looks through the scene's own ``persp`` camera
        exactly as the artist left it, so the framing is theirs. Nothing
        else changes -- the stick, ground plane, icon scale, hidden domes,
        wireframe display and burn-ins are all still applied.

        Everything this creates or changes -- the witness camera, the
        measuring stick, the ground plane, the tracked camera's icon scale,
        the panel flags, the selection and the current frame -- is undone
        before returning.  Must run AFTER the main playblast, so the stick
        and ground cannot leak into it.

        Returns:
            bool: True if the witness .mp4 was written.
        """
        if not self._find_ffmpeg():
            self.log("Witness playblast skipped  -- ffmpeg not found.")
            return False
        if resolution is None:
            resolution = self._get_image_plane_resolution(camera)
        pb_width, pb_height = resolution
        if pb_width > 1920:
            pb_height = int(round(pb_height * 1920.0 / pb_width))
            pb_width = 1920

        # Scaled-camera check. Read BEFORE the render mutates anything, and
        # reported for every shot camera in the scene -- a scaled camera
        # that is not the one being rendered still breaks the export, and
        # the log is the only place it would otherwise surface.
        scale_warning = Exporter._camera_scale_text(camera, start_frame)
        for cam in Exporter._scene_cameras():
            other = Exporter._camera_scale_text(cam, start_frame)
            if other:
                self.log("Camera scale: {} -- {} (scale a tracked camera "
                         "or its parent and the track no longer matches "
                         "the plate).".format(
                             cam.rsplit("|", 1)[-1], other))
        if scale_warning:
            self.log(
                "Camera scale: burning red '{}' warning into the QC "
                "movie.".format(scale_warning))

        created = []
        model_panel = None
        original_panel = {}
        original_cam = None
        original_isolate = False
        original_icon_scale = None
        original_far_clip = None
        far_clip_attr = None
        hidden_vis = []
        qc_bg_saved = None
        original_sel = cmds.ls(selection=True)
        original_time = cmds.currentTime(query=True)

        try:
            # Same forced blue background as the main QC render, so the
            # two movies match. Restored in the finally -- it is a global
            # user preference, not scene state.
            qc_bg_saved = Exporter._apply_qc_background()

            # Hide, for this render only, geo that must not appear in the
            # witness view; every original visibility is restored in the
            # finally, so the exported files are untouched.
            #  - Sky domes: they would occlude the witness view. Definite
            #    domes (incl. our EG_skydome) are found by name anywhere in
            #    the scene; any ambiguously named node the user confirmed
            #    comes in via hide_domes.
            #  - Tracking markers ('chisel'/'tracker'): scattered reference
            #    junk, found scene-wide like the domes. This render is a
            #    viewport playblast, so it shows the WHOLE scene, not just
            #    the assigned geo -- scoping the marker match to the
            #    assigned geo left every marker outside it on screen.
            hide_set = list(Exporter._find_skydomes())
            for extra in (list(hide_domes or [])
                          + Exporter._find_tracking_markers()):
                if extra not in hide_set:
                    hide_set.append(extra)
            self._trace(
                "Witness render hiding {} node(s): {}".format(
                    len(hide_set), hide_set))
            # A dome must NEVER reach this render, so a locked or driven
            # visibility -- an artist's dome on a vis switch, a keyed one,
            # a referenced one -- is forced rather than skipped: unlock
            # it and disconnect its driver, both put back in the finally.
            # Quietly giving up (the old behaviour) is what let a dome
            # into the qc movie, so a node that still cannot be hidden is
            # reported instead of swallowed.
            for node in hide_set:
                vis_attr = node + ".visibility"
                try:
                    locked = cmds.getAttr(vis_attr, lock=True)
                    src_plug = (cmds.listConnections(
                        vis_attr, source=True, destination=False,
                        plugs=True, skipConversionNodes=True)
                        or [None])[0]
                    # Recorded BEFORE anything is changed, so the finally
                    # restores whatever we got as far as changing.
                    hidden_vis.append(
                        (vis_attr, cmds.getAttr(vis_attr), locked,
                         src_plug))
                    if locked:
                        cmds.setAttr(vis_attr, lock=False)
                    if src_plug:
                        cmds.disconnectAttr(src_plug, vis_attr)
                    cmds.setAttr(vis_attr, False)
                except Exception as exc:
                    self.log(
                        "Warning: could not hide '{}' from the qc "
                        "render  -- it will be in the movie. See "
                        "Script Editor.".format(
                            node.rsplit("|", 1)[-1]))
                    sys.stderr.write(
                        LOG_PREFIX + " Witness hide failed for "
                        "{}: {}\n".format(node, exc))

            framing = self._witness_framing(
                camera, start_frame, end_frame, geo_nodes,
                exclude_nodes=hide_domes,
                include_keywords=standoff_geo_keywords,
                log_fn=self._trace)

            # Tall thin measuring stick at the origin, a real 6 ft in the
            # scene's unit, as a scale reference in the witness view.
            stick_h = Exporter._witness_stick_height()
            stick = cmds.polyCylinder(
                radius=stick_h * WITNESS_STICK_RADIUS_FRAC,
                height=stick_h,
                name="EG_witness_stick")[0]
            created.append(stick)
            # +half its height in Y so the base sits ON the ground plane.
            cmds.setAttr(stick + ".translateY", stick_h / 2.0)

            if auto_place:
                wit_cam = cmds.camera(
                    focalLength=WITNESS_FOCAL_LENGTH,
                    horizontalFilmAperture=WITNESS_FILM_APERTURE[0],
                    verticalFilmAperture=WITNESS_FILM_APERTURE[1],
                    farClipPlane=framing["far_clip"])[0]
                wit_cam = cmds.rename(wit_cam, "qc")
                created.append(wit_cam)
                eye = framing["eye"]
                for axis, value in zip("XYZ", eye):
                    cmds.setAttr(wit_cam + ".translate" + axis, value)
                # Level, so yaw is the whole rotation.
                cmds.setAttr(wit_cam + ".rotateX", 0.0)
                cmds.setAttr(wit_cam + ".rotateY", framing["yaw"])
                cmds.setAttr(wit_cam + ".rotateZ", 0.0)
            else:
                # The artist's own persp framing IS the shot here, so the
                # transform is left completely alone. Only the far clip is
                # pushed out, so the ground plane built below cannot be
                # clipped away; restored in the finally. Not even that
                # with keep_clip: persp is the artist's camera too.
                wit_cam = "persp"
                self.log(
                    "QC playblast using the persp camera  -- automatic "
                    "placement is off.")
                persp_shape = (cmds.listRelatives(
                    wit_cam, shapes=True, type="camera",
                    fullPath=True) or [None])[0]
                try:
                    attr = persp_shape + ".farClipPlane"
                    saved = cmds.getAttr(attr)
                    if (saved < framing["far_clip"]
                            and not self.keep_clip):
                        cmds.setAttr(attr, framing["far_clip"])
                        far_clip_attr, original_far_clip = attr, saved
                except Exception:
                    pass

            # Scale the tracked camera's viewport icon so it is legible
            # from the witness. locatorScale touches the icon only -- it
            # does not affect the render, unlike scaling the transform.
            # Proportional to the standoff: big enough to read at distance
            # in a large scene, but not a giant icon in a small one.
            if framing["cam_shape"]:
                icon_attr = framing["cam_shape"] + ".locatorScale"
                original_icon_scale = cmds.getAttr(icon_attr)
                icon_scale = max(
                    WITNESS_ICON_MIN_SCALE,
                    framing["standoff"] * WITNESS_ICON_SCALE_FRAC)
                cmds.setAttr(icon_attr, icon_scale)

            # Ground reference: an actual subdivided poly plane at y=0,
            # rendered as wireframe (the panel forces wireframe below), so a
            # grid always reads in the offscreen playblast where Maya's own
            # viewport grid does not. Sized to the standoff so it reaches
            # roughly the sky-dome extent and sits well beyond the camera,
            # and subdivided so the squares read at distance. Witness-only:
            # torn down with the rest of `created`.
            ground_size = framing["standoff"] * WITNESS_GROUND_EXTENT
            ground = cmds.polyPlane(
                width=ground_size, height=ground_size,
                subdivisionsX=WITNESS_GROUND_SUBDIV,
                subdivisionsY=WITNESS_GROUND_SUBDIV,
                createUVs=0, constructionHistory=False,
                name="EG_witness_ground")[0]
            created.append(ground)
            # Soft-red wireframe via a per-object draw override, so the
            # ground reads distinctly from the geo in the wireframe render.
            for gs in (cmds.listRelatives(
                    ground, shapes=True, fullPath=True) or []):
                try:
                    cmds.setAttr(gs + ".overrideEnabled", 1)
                    cmds.setAttr(gs + ".overrideRGBColors", 1)
                    cmds.setAttr(gs + ".overrideColorRGB",
                                 *WITNESS_GROUND_COLOR, type="double3")
                except Exception:
                    pass

            for panel in (cmds.getPanel(visiblePanels=True) or []):
                if cmds.getPanel(typeOf=panel) == "modelPanel":
                    model_panel = panel
                    break
            if not model_panel:
                panels = cmds.getPanel(type="modelPanel") or []
                if panels:
                    model_panel = panels[0]
            if not model_panel:
                self.log("Witness playblast skipped  -- no model panel.")
                return False

            for flag in ("grid", "cameras", "imagePlane",
                         "displayAppearance"):
                original_panel[flag] = cmds.modelEditor(
                    model_panel, query=True, **{flag: True})
            cmds.modelEditor(
                model_panel, edit=True, grid=False, cameras=True,
                imagePlane=False, displayAppearance="wireframe")

            original_cam = cmds.modelPanel(
                model_panel, query=True, camera=True)
            # An isolation the artist left on in this panel would hide
            # the witness camera, stick and ground; switch it off for
            # the render (its members are kept and come back with it).
            original_isolate = cmds.isolateSelect(
                model_panel, query=True, state=True)
            if original_isolate:
                cmds.isolateSelect(model_panel, state=False)
            cmds.lookThru(model_panel, wit_cam)
            try:
                cmds.setFocus(model_panel)
            except Exception:
                pass

            cmds.select(clear=True)
            self._trace("Rendering witness pass...")
            tmp_dir = os.path.dirname(tmp_png_file)
            if not os.path.exists(tmp_dir):
                os.makedirs(tmp_dir)
            cmds.refresh(force=True)
            Exporter._clear_png_sequence(tmp_png_file)
            cmds.playblast(
                filename=tmp_png_file,
                format="image",
                compression="png",
                startTime=start_frame,
                endTime=end_frame,
                forceOverwrite=True,
                sequenceTime=False,
                clearCache=True,
                viewer=False,
                showOrnaments=False,
                framePadding=4,
                percent=100,
                quality=100,
                widthHeight=[pb_width, pb_height],
            )

            # The burn-ins are the only labelling this movie gets, so say
            # so in the log when one cannot be drawn instead of shipping a
            # nameless QC movie silently.
            if shot_name and self._has_drawtext():
                self.log("Witness QC burn-in shot name: {}".format(shot_name))
            else:
                self.log(
                    "Witness QC burn-ins skipped -- shot name {}, "
                    "ffmpeg drawtext {}.".format(
                        "ok" if shot_name else "MISSING",
                        "ok" if self._has_drawtext() else "MISSING"))

            encode_ok = self._encode_mp4(
                tmp_dir, os.path.basename(tmp_png_file), start_frame,
                output_mp4,
                show_hud=False,
                frame_overlay=True,
                plate_name=shot_name,
                warn_text=scale_warning,
                resolution=(pb_width, pb_height))
            if encode_ok:
                self._cleanup_temp_pngs(tmp_dir)
            else:
                self.log(
                    "Witness encode failed  -- temp PNGs kept at "
                    "{}".format(tmp_dir))
            return encode_ok

        except Exception as e:
            self._log_error("Witness playblast", e)
            return False

        finally:
            if model_panel:
                for flag, value in original_panel.items():
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True, **{flag: value})
                    except Exception:
                        pass
                if original_cam:
                    try:
                        cmds.lookThru(model_panel, original_cam)
                    except Exception:
                        pass
                if original_isolate:
                    try:
                        cmds.isolateSelect(model_panel, state=True)
                    except Exception:
                        pass
            if original_icon_scale is not None:
                try:
                    cmds.setAttr(
                        framing["cam_shape"] + ".locatorScale",
                        original_icon_scale)
                except Exception:
                    pass
            if original_far_clip is not None:
                try:
                    cmds.setAttr(far_clip_attr, original_far_clip)
                except Exception:
                    pass
            # Undo the force-hide in the reverse order it was applied:
            # value, then the driver connection, then the lock.
            for vis_attr, vis_value, was_locked, src_plug in hidden_vis:
                try:
                    cmds.setAttr(vis_attr, vis_value)
                except Exception:
                    pass
                if src_plug:
                    try:
                        cmds.connectAttr(src_plug, vis_attr, force=True)
                    except Exception:
                        pass
                if was_locked:
                    try:
                        cmds.setAttr(vis_attr, lock=True)
                    except Exception:
                        pass
            for node in created:
                try:
                    if cmds.objExists(node):
                        cmds.delete(node)
                except Exception:
                    pass
            try:
                cmds.currentTime(original_time)
                if original_sel:
                    cmds.select(original_sel, replace=True)
                else:
                    cmds.select(clear=True)
            except Exception:
                pass
            Exporter._restore_qc_background(qc_bg_saved)

    @staticmethod
    def _build_bipyramid_array(camera, start_frame):
        """Build the Array Cam's grid of triangular bipyramids.

        ARRAY_CAM_COUNT^3 bipyramids in a lattice aligned to the scene
        axes: columns along world X, rows along world Y and depth layers
        along world Z, ARRAY_CAM_SPACING_FT apart. Fixed real-world sizes,
        so the lens has no say; the camera only sets the placement: the
        lattice is centred on its start_frame view axis,
        ARRAY_CAM_DISTANCE_FT plus half the lattice depth in front of it.
        Then left WORLD-LOCKED, so any later camera motion shows up as the
        lattice drifting against the plate.
        Each bipyramid's axis is world Y. Drawn as a bright wireframe
        (overrideShading off) so the plate stays readable.

        Returns:
            str: The array's top group (delete it to tear everything down).
        """
        import maya.api.OpenMaya as om

        cam_shape = cmds.listRelatives(
            camera, shapes=True, type="camera", fullPath=True)[0]
        # Same unit conversion as the witness stick: a real distance in
        # feet, whatever the scene's linear unit.
        units_per_ft = (Exporter._witness_stick_height()
                        / WITNESS_STICK_HEIGHT_FT)
        dist = max(ARRAY_CAM_DISTANCE_FT * units_per_ft,
                   2.0 * cmds.getAttr(cam_shape + ".nearClipPlane"))
        step = ARRAY_CAM_SPACING_FT * units_per_ft
        half = step * ARRAY_CAM_COUNT / 2.0
        size = ARRAY_CAM_ITEM_FT * units_per_ft
        radius = size * 0.25
        tip = size * 0.4

        # One bipyramid mesh: a 3-vertex equator in local XZ plus a top
        # and bottom tip on Y, six outward-facing triangles.
        pts = [om.MPoint(radius * math.cos(a), 0.0, radius * math.sin(a))
               for a in (math.radians(90 + 120 * i) for i in range(3))]
        pts += [om.MPoint(0.0, tip, 0.0), om.MPoint(0.0, -tip, 0.0)]
        connects = []
        for i in range(3):
            j = (i + 1) % 3
            connects += [j, i, 3, i, j, 4]
        mesh_obj = om.MFnMesh().create(pts, [3] * 6, connects)
        proto = cmds.rename(
            om.MFnDagNode(mesh_obj).fullPathName(), "EG_array_bipyramid")
        for shape in cmds.listRelatives(
                proto, shapes=True, fullPath=True) or []:
            cmds.sets(shape, edit=True, forceElement="initialShadingGroup")
            cmds.setAttr(shape + ".overrideEnabled", 1)
            cmds.setAttr(shape + ".overrideShading", 0)
            cmds.setAttr(shape + ".overrideRGBColors", 1)
            cmds.setAttr(shape + ".overrideColorRGB",
                         *ARRAY_CAM_COLOR, type="double3")

        grp = cmds.group(empty=True, name="EG_array_GRP")
        proto = cmds.parent(proto, grp)[0]
        items = [proto] + [
            cmds.instance(proto)[0]
            for _ in range(ARRAY_CAM_COUNT ** 3 - 1)]
        for idx, item in enumerate(items):
            col = idx % ARRAY_CAM_COUNT
            row = (idx // ARRAY_CAM_COUNT) % ARRAY_CAM_COUNT
            layer = idx // (ARRAY_CAM_COUNT * ARRAY_CAM_COUNT)
            cmds.xform(item, translation=(
                -half + step * (col + 0.5),
                -half + step * (row + 0.5),
                -half + step * (layer + 0.5)))
        # Scene-axis layout above; the group only takes a translation, to
        # the start-frame point dist + half down the camera's view axis
        # (normalised, so camera scale cannot move it), and never moves.
        cam_mtx = om.MMatrix(cmds.getAttr(
            camera + ".worldMatrix", time=start_frame))
        view_dir = (om.MVector(0.0, 0.0, -1.0) * cam_mtx).normal()
        centre = (om.MPoint(0.0, 0.0, 0.0) * cam_mtx
                  + view_dir * (dist + half))
        cmds.xform(grp, worldSpace=True,
                   translation=(centre.x, centre.y, centre.z))
        # Static in the scene: no constraint, parent or connection to the
        # camera, and the pose is locked so nothing can drive it later.
        for attr in ("translate", "rotate", "scale", "shear"):
            cmds.setAttr(grp + "." + attr, lock=True)
        return grp

    def export_array_playblast(self, output_mp4, tmp_png_file, camera,
                               start_frame, end_frame, shot_name=None,
                               geo_nodes=None, hide_domes=None):
        """Render the Array Cam movie (Camera Track).

        A second .mp4 through the tracked camera showing only its plate,
        the geo assigned in the tool (geo_nodes, minus any sky dome, which
        would cover the plate) and a world-locked 10 x 10 x 10 lattice of
        wireframe bipyramids posed just in front of the camera at
        start_frame (see _build_bipyramid_array). Near geometry exaggerates parallax, so
        any camera drift or jitter the track carries is obvious. Burn-ins
        match the witness movie: frame counter and shot name, no HUD.

        Everything this creates or changes is undone before returning.

        Returns:
            bool: True if the .mp4 was written.
        """
        if not self._find_ffmpeg():
            self.log("Array Cam playblast skipped  -- ffmpeg not found.")
            return False
        if not camera or not cmds.objExists(camera):
            self.log("Array Cam playblast skipped  -- no camera.")
            return False
        pb_width, pb_height = self._get_image_plane_resolution(camera)
        if pb_width > 1920:
            pb_height = int(round(pb_height * 1920.0 / pb_width))
            pb_width = 1920

        grp = None
        model_panel = None
        original_panel = {}
        original_cam = None
        original_isolate = None
        original_isolate_members = None
        qc_bg_saved = None
        saved_attrs = {}
        original_sel = cmds.ls(selection=True)
        original_time = cmds.currentTime(query=True)

        try:
            qc_bg_saved = Exporter._apply_qc_background()
            grp = Exporter._build_bipyramid_array(camera, start_frame)

            # The assigned geo rides along, except sky domes: the plate is
            # pushed past everything below, so a dome would cover it.
            domes = set(cmds.ls(
                Exporter._find_skydomes() + list(hide_domes or []),
                long=True))
            geo = [g for g in (geo_nodes or [])
                   if cmds.objExists(g)
                   and not set(cmds.ls(g, long=True)) & domes]

            # The array and the geo must sit inside the far clip and in
            # front of the plate from every shot frame, or they are
            # clipped or drawn over. Push the plate just past the farthest
            # of them from any camera position, and the far clip past it.
            bb = cmds.exactWorldBoundingBox(grp)
            corners = [(x, y, z) for x in (bb[0], bb[3])
                       for y in (bb[1], bb[4]) for z in (bb[2], bb[5])]
            reach = 0.0
            for f in range(int(start_frame), int(end_frame) + 1):
                m = cmds.getAttr(camera + ".worldMatrix", time=f)
                reach = max(reach, max(
                    math.sqrt((c[0] - m[12]) ** 2 + (c[1] - m[13]) ** 2
                              + (c[2] - m[14]) ** 2) for c in corners))
            if geo:
                geo_far = Exporter.compute_far_distance(
                    camera, geo,
                    frames=range(int(start_frame), int(end_frame) + 1))
                if geo_far:
                    reach = max(reach, geo_far)
            cam_shapes = cmds.listRelatives(
                camera, shapes=True, type="camera") or []
            image_planes = []
            for cs in cam_shapes:
                image_planes += cmds.listConnections(
                    cs + ".imagePlane", type="imagePlane") or []
            if self.keep_clip:
                # The far clip stays put, so the plate stops short of it.
                # Whatever is past the artist's far clip is clipped.
                far = max(cmds.getAttr(cs + ".farClipPlane")
                          for cs in cam_shapes)
                pushes = [(ip + ".depth",
                           min(reach * 1.05, far * BYPASS_PLATE_FAR_RATIO))
                          for ip in image_planes]
            else:
                pushes = ([(ip + ".depth", reach * 1.05)
                           for ip in image_planes]
                          + [(cs + ".farClipPlane", reach * 1.1)
                             for cs in cam_shapes])
            for attr, value in pushes:
                try:
                    saved = cmds.getAttr(attr)
                    if saved < value:
                        cmds.setAttr(attr, value)
                        saved_attrs[attr] = saved
                except Exception as e:
                    self.log("Array Cam: could not set {}  -- {}".format(
                        attr, e))

            for panel in (cmds.getPanel(visiblePanels=True) or []):
                if cmds.getPanel(typeOf=panel) == "modelPanel":
                    model_panel = panel
                    break
            if not model_panel:
                panels = cmds.getPanel(type="modelPanel") or []
                if panels:
                    model_panel = panels[0]
            if not model_panel:
                self.log("Array Cam playblast skipped  -- no model panel.")
                return False

            for flag in ("grid", "cameras", "imagePlane",
                         "displayAppearance", "wireframeOnShaded"):
                original_panel[flag] = cmds.modelEditor(
                    model_panel, query=True, **{flag: True})
            cmds.modelEditor(
                model_panel, edit=True, grid=False, cameras=False,
                imagePlane=True, displayAppearance="smoothShaded",
                wireframeOnShaded=False)

            # Isolate the array, the assigned geo, the camera and its
            # image planes, so nothing else in the scene is in frame.
            original_isolate = cmds.isolateSelect(
                model_panel, query=True, state=True)
            original_isolate_members = Exporter._isolate_members(
                model_panel)
            cmds.isolateSelect(model_panel, state=True)
            Exporter._set_isolate_members(model_panel, [])
            cmds.isolateSelect(model_panel, addDagObject=grp)
            for g in geo:
                try:
                    cmds.isolateSelect(model_panel, addDagObject=g)
                except Exception:
                    pass
            cmds.isolateSelect(model_panel, addDagObject=camera)
            for ip in image_planes:
                try:
                    cmds.isolateSelect(model_panel, addDagObject=ip)
                except Exception:
                    pass

            original_cam = cmds.modelPanel(
                model_panel, query=True, camera=True)
            cmds.lookThru(model_panel, camera)
            try:
                cmds.setFocus(model_panel)
            except Exception:
                pass

            cmds.select(clear=True)
            self._trace("Rendering Array Cam pass...")
            tmp_dir = os.path.dirname(tmp_png_file)
            if not os.path.exists(tmp_dir):
                os.makedirs(tmp_dir)
            cmds.refresh(force=True)
            Exporter._clear_png_sequence(tmp_png_file)
            cmds.playblast(
                filename=tmp_png_file,
                format="image",
                compression="png",
                startTime=start_frame,
                endTime=end_frame,
                forceOverwrite=True,
                sequenceTime=False,
                clearCache=True,
                viewer=False,
                showOrnaments=False,
                framePadding=4,
                percent=100,
                quality=100,
                widthHeight=[pb_width, pb_height],
            )

            encode_ok = self._encode_mp4(
                tmp_dir, os.path.basename(tmp_png_file), start_frame,
                output_mp4,
                show_hud=False,
                frame_overlay=True,
                plate_name=shot_name,
                resolution=(pb_width, pb_height))
            if encode_ok:
                self._cleanup_temp_pngs(tmp_dir)
            else:
                self.log(
                    "Array Cam encode failed  -- temp PNGs kept at "
                    "{}".format(tmp_dir))
            return encode_ok

        except Exception as e:
            self._log_error("Array Cam playblast", e)
            return False

        finally:
            if model_panel:
                if original_isolate is not None:
                    Exporter._set_isolate_members(
                        model_panel, original_isolate_members)
                    try:
                        cmds.isolateSelect(
                            model_panel, state=original_isolate)
                    except Exception:
                        pass
                for flag, value in original_panel.items():
                    try:
                        cmds.modelEditor(
                            model_panel, edit=True, **{flag: value})
                    except Exception:
                        pass
                if original_cam:
                    try:
                        cmds.lookThru(model_panel, original_cam)
                    except Exception:
                        pass
            for attr, value in saved_attrs.items():
                try:
                    cmds.setAttr(attr, value)
                except Exception:
                    pass
            if grp and cmds.objExists(grp):
                try:
                    cmds.delete(grp)
                except Exception:
                    pass
            try:
                cmds.currentTime(original_time)
                if original_sel:
                    cmds.select(original_sel, replace=True)
                else:
                    cmds.select(clear=True)
            except Exception:
                pass
            Exporter._restore_qc_background(qc_bg_saved)

    # --- Colour Management Helper ---

    def _ensure_playblast_raw_srgb(self):
        """Set the Prefs > Color Management > Playblast output
        transform to Raw (sRGB) if it isn't already.

        Uses ``outputTransformNames`` (the list accepted by the
        ``outputTransformName`` flag) so this works across synColor,
        ACES, and custom OCIO configs.  The change is left in the
        scene intentionally.
        """
        # --- Collect available output transforms ---
        output_transform_names = []
        try:
            output_transform_names = (
                cmds.colorManagementPrefs(
                    query=True, outputTransformNames=True) or [])
        except Exception as exc:
            sys.stderr.write(
                LOG_PREFIX + " outputTransformNames query "
                "failed: {}\n".format(exc))

        # --- Find a Raw candidate ---
        def _find_raw(names):
            """Return the first name that looks like a Raw / sRGB
            passthrough, or None."""
            for n in names:
                if n == "Raw":
                    return n
            for n in names:
                if n.startswith("Raw"):
                    return n
            for n in names:
                if "raw" in n.lower() and "srgb" in n.lower():
                    return n
            for n in names:
                if "raw" in n.lower():
                    return n
            return None

        chosen_name = _find_raw(output_transform_names)

        if not chosen_name:
            # Log viewNames too for diagnostics.
            view_names = []
            try:
                view_names = (
                    cmds.colorManagementPrefs(
                        query=True, viewNames=True) or [])
            except Exception:
                pass
            sys.stderr.write(
                LOG_PREFIX + " No Raw output transform found "
                "in OCIO config.\n")
            self.log(
                "Color management: Raw not found. "
                "See Script Editor.")
            return

        # --- Query what is currently set ---
        current_otn = None
        current_use_vt = None
        current_enabled = None
        try:
            current_otn = cmds.colorManagementPrefs(
                query=True, outputTransformName=True,
                outputTarget="playblast")
        except Exception:
            pass
        try:
            current_use_vt = cmds.colorManagementPrefs(
                query=True, outputUseViewTransform=True,
                outputTarget="playblast")
        except Exception:
            pass
        try:
            current_enabled = cmds.colorManagementPrefs(
                query=True, outputTransformEnabled=True,
                outputTarget="playblast")
        except Exception:
            pass
        sys.stderr.write(
            LOG_PREFIX + " Playblast color: current='{}', "
            "useViewTransform={}, enabled={}, target='{}'\n".format(
                current_otn, current_use_vt, current_enabled,
                chosen_name))

        # Raw only applies while the output transform is enabled: a
        # disabled one with the right name still playblasts untransformed.
        if (current_otn == chosen_name and not current_use_vt
                and current_enabled):
            return

        # --- Apply the setting ---
        # Disable "Use View Transform" for playblast so Maya uses
        # our explicit outputTransformName instead of inheriting
        # whatever the viewport is set to.
        self._trace("Setting color management to Raw...")
        try:
            cmds.colorManagementPrefs(
                edit=True,
                outputUseViewTransform=False,
                outputTarget="playblast")
        except Exception as exc:
            sys.stderr.write(
                LOG_PREFIX + " outputUseViewTransform "
                "failed: {}\n".format(exc))
        try:
            cmds.colorManagementPrefs(
                edit=True,
                outputTransformEnabled=True,
                outputTarget="playblast")
        except Exception as exc:
            sys.stderr.write(
                LOG_PREFIX + " outputTransformEnabled "
                "failed: {}\n".format(exc))
        try:
            cmds.colorManagementPrefs(
                edit=True,
                outputTransformName=chosen_name,
                outputTarget="playblast")
        except Exception as exc:
            sys.stderr.write(
                LOG_PREFIX + " outputTransformName "
                "failed: {}\n".format(exc))
        try:
            cmds.colorManagementPrefs(refresh=True)
        except Exception:
            pass

        # --- Verify it took effect ---
        verify_otn = None
        try:
            verify_otn = cmds.colorManagementPrefs(
                query=True, outputTransformName=True,
                outputTarget="playblast")
        except Exception:
            pass
        if verify_otn != chosen_name:
            sys.stderr.write(
                LOG_PREFIX + " Color management verification "
                "failed. Expected '{}', got '{}'.\n".format(
                    chosen_name, verify_otn))

    # --- JSX Helper Methods ---

    # Maya's named time units.  Every other unit that names a rate
    # -- "25fps", "48fps", "119.88fps", "29.97df" -- carries the
    # number in the string itself and is parsed by _FPS_UNIT_RE, so a
    # scene on a custom rate exports at that rate instead of silently
    # falling back to 24.  Only units that name no rate at all
    # ("sec", "min", "hour", "millisec") reach the fallback.
    _FPS_NAMED_UNITS = {
        "game": 15.0,
        "film": 24.0,
        "pal": 25.0,
        "ntsc": 30.0,
        "show": 48.0,
        "palf": 50.0,
        "ntscf": 60.0,
    }
    _FPS_UNIT_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:fps|df)$")

    def _get_fps(self):
        """Map Maya's current time unit to FPS float.

        The scene's own time unit is the single source of truth --
        ExportGenie never sets it.  An unrecognized unit falls back to
        24 fps and says so in the tool log, so a wrong-speed playblast
        is caught at export rather than in dailies.
        """
        unit = cmds.currentUnit(query=True, time=True)
        if unit in self._FPS_NAMED_UNITS:
            return self._FPS_NAMED_UNITS[unit]
        match = self._FPS_UNIT_RE.match(unit or "")
        if match:
            return float(match.group(1))
        if not self._fps_warned:
            self._fps_warned = True
            self.log(
                "Scene time unit '{}' names no frame rate  -- "
                "exporting at 24 fps.".format(unit))
        return 24.0

    @staticmethod
    def _sanitize_jsx_var(name):
        """Clean a name for use as a JavaScript variable name."""
        sanitized = re.sub(r"[^a-zA-Z0-9_]", "_", name)
        if sanitized and sanitized[0].isdigit():
            sanitized = "obj_" + sanitized
        return sanitized or "unnamed"

    @staticmethod
    def _escape_jsx_string(name):
        """Escape text for a single-quoted JavaScript string literal.

        Backslash and quote are escaped; anything outside printable
        ASCII (accents, CJK, control characters, line breaks) becomes a
        \\uXXXX escape, so the literal survives however After Effects
        decodes the file.
        """
        out = []
        for ch in name:
            if ch in "\\'":
                out.append("\\" + ch)
            elif " " <= ch <= "~":
                out.append(ch)
            else:
                data = ch.encode("utf-16-be")
                for i in range(0, len(data), 2):
                    out.append("\\u{:04x}".format(
                        (data[i] << 8) | data[i + 1]))
        return "".join(out)

    @staticmethod
    def _jsx_header(scene_name):
        """Generate JSX file header lines."""
        lines = []
        lines.append("// Auto-generated JSX from Export Genie {}".format(
            TOOL_VERSION))
        lines.append("// Scene: {}".format(scene_name))
        lines.append("// Coordinate system: Maya Y-up converted to AE")
        lines.append("")
        lines.append("app.activate();")
        lines.append("")
        return lines

    @staticmethod
    def _jsx_helpers():
        """Generate JSX helper functions."""
        lines = []
        lines.append("function findComp(nm) {")
        lines.append("    var i, n, prjitm;")
        lines.append("")
        lines.append("    prjitm = app.project.items;")
        lines.append("    n = prjitm.length;")
        lines.append("    for (i = 1; i <= n; i++) {")
        lines.append("        if (prjitm[i].name == nm)")
        lines.append("            return prjitm[i];")
        lines.append("    }")
        lines.append("    return null;")
        lines.append("}")
        lines.append("")
        lines.append("function firstComp() {")
        lines.append("    var i, n, prjitm;")
        lines.append("")
        lines.append("    if (app.project.activeItem.typeName == \"Composition\")")
        lines.append("        return app.project.activeItem;")
        lines.append("")
        lines.append("    prjitm = app.project.items;")
        lines.append("    n = prjitm.length;")
        lines.append("    for (i = 1; i <= n; i++) {")
        lines.append("        if (prjitm[i].typeName == \"Composition\")")
        lines.append("            return prjitm[i];")
        lines.append("    }")
        lines.append("    return null;")
        lines.append("}")
        lines.append("")
        lines.append("function deselectAll(items) {")
        lines.append("    var i, itm;")
        lines.append("")
        lines.append("    for (i = 1; i <= items.length; i++) {")
        lines.append("        itm = items[i];")
        lines.append("        if (itm instanceof FolderItem)")
        lines.append("            deselectAll(itm.items);")
        lines.append("        itm.selected = false;")
        lines.append("    };")
        lines.append("}")
        lines.append("")
        return lines

    @staticmethod
    def _jsx_footer():
        """Generate JSX file footer lines."""
        lines = []
        lines.append("// Open comp in viewer")
        lines.append("comp.selected = true;")
        lines.append("deselectAll(app.project.items);")
        lines.append("comp.selected = true;")
        lines.append("comp.openInViewer();")
        lines.append("")
        lines.append("app.endUndoGroup();")
        lines.append("alert('Scene import complete!');")
        lines.append("")
        lines.append("} // End SceneImportFunction")
        lines.append("")
        lines.append("SceneImportFunction();")
        return lines

    # --- JSX Coordinate Conversion ---

    @staticmethod
    def _compute_ae_scale(camera):
        """Compute the Maya-to-AE-pixel scale.

        SynthEyes uses rescale = 10, calibrated for its internal inch-based
        unit system. We convert from whatever Maya's linear unit is to
        match that convention.
        """
        return 10.0 * Exporter._cm_per_ui_unit() / 2.54

    @staticmethod
    def _cm_per_ui_unit():
        """Centimeters in one of the scene's linear UI units.

        Matrices (xform -matrix, getAttr .worldMatrix) are always in
        centimeters; bounding boxes and translate are in UI units.
        """
        unit = cmds.currentUnit(query=True, linear=True)
        cm_per_unit = {
            'mm': 0.1, 'cm': 1.0, 'in': 2.54,
            'ft': 30.48, 'yd': 91.44, 'm': 100.0,
        }
        return cm_per_unit.get(unit, 1.0)

    @staticmethod
    def _get_image_plane_path(camera):
        """Return the file path from the camera's image plane, or None.

        Silently returns None if there is no image plane, no file path,
        or any error occurs.
        """
        try:
            cam_shapes = cmds.listRelatives(
                camera, shapes=True, type="camera") or []
            if not cam_shapes:
                return None
            img_planes = cmds.listConnections(
                cam_shapes[0] + ".imagePlane", type="imagePlane") or []
            if not img_planes:
                return None
            path = cmds.getAttr(img_planes[0] + ".imageName")
            if path and path.strip():
                return path.strip()
            return None
        except Exception:
            return None

    @staticmethod
    def _expand_to_renderable_shapes(nodes, log_fn=None):
        """Return a deduped list of non-intermediate mesh /
        nurbsSurface / subdiv shapes under ``nodes``.

        Necessary because ``cmds.exactWorldBoundingBox`` on a top-level
        group does not reliably traverse deep / referenced descendants
        (it has been observed to skip grandchild shapes under nested
        transforms, silently truncating the world bbox to whatever
        shapes sit one or two levels down). Enumerating explicitly
        and passing the shape list directly to
        ``exactWorldBoundingBox`` guarantees every renderable
        descendant contributes.

        When ``log_fn`` is supplied, each input is annotated with
        whether it resolved uniquely, its node type, how many descendant
        shapes were located, and how many survived the
        ``intermediateObject`` filter -- exposing the silent failure
        modes (DAG ambiguity, empty groups, all-intermediate shapes).
        """
        SHAPE_TYPES = ("mesh", "nurbsSurface", "subdiv")
        out = []
        seen = set()
        for n in nodes or []:
            if not n:
                if log_fn:
                    log_fn(
                        "Auto-fit walk: blank entry; skipping.")
                continue
            # Resolve all DAG matches for the user's short name so we
            # log ambiguity and can still walk every match instead of
            # tripping on listRelatives' "more than one object matches"
            # behavior.
            try:
                matches = cmds.ls(n, long=True) or []
            except Exception as exc:
                matches = []
                if log_fn:
                    log_fn(
                        "Auto-fit walk '{}': ls() failed: {}".format(
                            n, exc))
            if not matches:
                if log_fn:
                    log_fn(
                        "Auto-fit walk '{}': not found in scene "
                        "(cmds.ls returned nothing).".format(n))
                continue
            if log_fn and len(matches) > 1:
                log_fn(
                    "Auto-fit walk '{}': AMBIGUOUS - matched {} DAG "
                    "paths: {}".format(n, len(matches), matches))
            for path in matches:
                try:
                    ntype = cmds.nodeType(path)
                except Exception:
                    ntype = "<unknown>"
                candidates = []
                if ntype in SHAPE_TYPES:
                    candidates.append(path)
                # Walk every descendant (transform AND shape) without
                # the shape filter. Combining ``shapes=True`` with
                # ``allDescendents=True`` has been observed to return
                # nothing under certain hierarchies / Maya versions
                # (notably groups containing referenced rigs), so we
                # do the type filter ourselves via ``cmds.ls``.
                try:
                    all_descs = cmds.listRelatives(
                        path, allDescendents=True,
                        fullPath=True) or []
                except Exception as exc:
                    all_descs = []
                    if log_fn:
                        log_fn(
                            "Auto-fit walk '{}': listRelatives failed: "
                            "{}".format(path, exc))
                shape_descs = []
                if all_descs:
                    try:
                        shape_descs = cmds.ls(
                            all_descs, long=True,
                            type=list(SHAPE_TYPES)) or []
                    except Exception as exc:
                        if log_fn:
                            log_fn(
                                "Auto-fit walk '{}': cmds.ls type-filter "
                                "failed: {}".format(path, exc))
                if log_fn:
                    log_fn(
                        "Auto-fit walk '{}' ({}): {} total descendant "
                        "node(s), {} of type {}.".format(
                            path, ntype, len(all_descs),
                            len(shape_descs), SHAPE_TYPES))
                candidates.extend(shape_descs)
                # One batched query instead of a getAttr per shape.
                try:
                    intermediates = set(cmds.ls(
                        candidates, long=True,
                        intermediateObjects=True) or [])
                except Exception:
                    intermediates = set()
                kept_paths = []
                dropped_intermediate = []
                for s in candidates:
                    if s in intermediates:
                        dropped_intermediate.append(s)
                        continue
                    if s in seen:
                        continue
                    seen.add(s)
                    out.append(s)
                    kept_paths.append(s)
                if log_fn:
                    log_fn(
                        "Auto-fit walk '{}': {} shape(s) kept after "
                        "intermediate/dedup filter; {} intermediate "
                        "dropped.".format(
                            path, len(kept_paths),
                            len(dropped_intermediate)))
                    # (Per-shape bbox logging removed -- it doubled
                    # every bbox evaluation; the per-frame combined
                    # bbox is already logged by compute_far_distance.)
                    for s in kept_paths:
                        log_fn("  KEEP {}".format(s))
                    for s in dropped_intermediate:
                        log_fn("  DROP-INTERMEDIATE {}".format(s))
        return out

    @staticmethod
    def compute_far_distance(camera, geo_nodes,
                             frames=None, padding=1.0,
                             log_fn=None):
        """Return the maximum forward-axis depth of `geo_nodes` from
        `camera`, expressed in the camera's LOCAL space (matching the
        units of ``imagePlane.depth`` and ``camera.farClipPlane``).

        The image plane is parented under the camera shape, so its
        ``.depth`` attribute is evaluated in the camera transform's
        own local space. If the camera (or any of its parents) is
        scaled -- typical for SynthEyes-tracked plates, where the
        root group is often scaled by 0.05 -- a depth computed in
        world units lands at the wrong place by exactly that scale
        factor. Same for ``farClipPlane``.

        Implementation: build the camera's world-to-local matrix and
        transform every shape bbox corner into camera-relative
        coordinates, then take the largest ``-Z`` component (Maya
        cameras look down their local ``-Z``). This is correct under
        any combination of parent translate/rotate/scale/pivots.

        Returns ``None`` if there are no usable inputs or the farthest
        corner sits behind the camera at every sampled frame.
        """
        if not camera:
            return None
        result = Exporter.compute_far_distances(
            [camera], geo_nodes, frames=frames, padding=padding,
            log_fn=log_fn)
        return result.get(camera)

    @staticmethod
    def compute_far_distances(cameras, geo_nodes,
                              frames=None, padding=1.0,
                              log_fn=None):
        """Multi-camera variant of :meth:`compute_far_distance`.

        The world-space geo bboxes are camera-independent, so each
        sample frame is scrubbed and measured exactly once and the
        cached bbox corners are transformed by every camera's inverse
        matrix -- an Nx reduction in scene evaluations for N cameras.

        Returns ``{camera: far or None}``.
        """
        cameras = [c for c in (cameras or [])
                   if c and cmds.objExists(c)]
        if not cameras:
            return {}
        shapes = Exporter._expand_to_renderable_shapes(
            geo_nodes, log_fn=log_fn)
        if not shapes:
            if log_fn:
                log_fn(
                    "Auto-fit: no renderable shapes under {}; "
                    "skipping depth update.".format(
                        list(geo_nodes or [])))
            return {}
        if log_fn:
            log_fn(
                "Auto-fit: measuring {} shape(s) under {} input "
                "node(s).".format(len(shapes), len(geo_nodes or [])))

        try:
            import maya.api.OpenMaya as om
        except Exception as exc:
            if log_fn:
                log_fn(
                    "Auto-fit: OpenMaya import failed ({}); cannot "
                    "compute local-space depth.".format(exc))
            return {}

        if not frames:
            frames = [cmds.currentTime(query=True)]
        saved = cmds.currentTime(query=True)
        max_fwd = {cam: 0.0 for cam in cameras}
        try:
            for f in frames:
                try:
                    cmds.currentTime(f, edit=True)
                except Exception:
                    continue
                cam_invs = {}
                for cam in cameras:
                    try:
                        cam_mat = om.MMatrix(
                            cmds.xform(
                                cam, query=True, worldSpace=True,
                                matrix=True))
                        cam_invs[cam] = (cam_mat, cam_mat.inverse())
                    except Exception as exc:
                        if log_fn:
                            log_fn(
                                "Auto-fit f{}: camera matrix query "
                                "failed on {}: {}".format(
                                    int(f), cam, exc))
                if not cam_invs:
                    continue
                # Collect every shape's bbox corners once for this
                # frame; the per-camera work below is pure math.
                corners = []
                world_bb_min = [float("inf")] * 3
                world_bb_max = [float("-inf")] * 3
                for s in shapes:
                    try:
                        bb = cmds.exactWorldBoundingBox(s)
                    except Exception:
                        continue
                    for i in range(3):
                        if bb[i] < world_bb_min[i]:
                            world_bb_min[i] = bb[i]
                        if bb[i + 3] > world_bb_max[i]:
                            world_bb_max[i] = bb[i + 3]
                    for gx in (bb[0], bb[3]):
                        for gy in (bb[1], bb[4]):
                            for gz in (bb[2], bb[5]):
                                corners.append(
                                    om.MPoint(gx, gy, gz, 1.0))
                # Track max -Z (forward) across every corner after
                # world->camera-local transform, per camera.
                for cam, (cam_mat, cam_inv) in cam_invs.items():
                    frame_max = 0.0
                    for p in corners:
                        pl = p * cam_inv
                        fwd = -pl.z
                        if fwd > frame_max:
                            frame_max = fwd
                    if frame_max > max_fwd[cam]:
                        max_fwd[cam] = frame_max
                    if log_fn:
                        # Also surface the per-axis scale of the
                        # camera's world matrix so the user can see
                        # how local units relate to world units
                        # (e.g. 0.05 means 1 local unit == 0.05
                        # world units).
                        sx = (cam_mat[0] ** 2 + cam_mat[1] ** 2
                              + cam_mat[2] ** 2) ** 0.5
                        log_fn(
                            "Auto-fit f{} [{}]: world bbox "
                            "x[{:.1f},{:.1f}] "
                            "y[{:.1f},{:.1f}] z[{:.1f},{:.1f}], camera "
                            "world scale~{:.4f}, max forward depth "
                            "(local) {:.2f}".format(
                                int(f), cam,
                                world_bb_min[0], world_bb_max[0],
                                world_bb_min[1], world_bb_max[1],
                                world_bb_min[2], world_bb_max[2],
                                sx, frame_max))
        finally:
            try:
                cmds.currentTime(saved, edit=True)
            except Exception:
                pass
        return {
            cam: (max_fwd[cam] + padding) if max_fwd[cam] > 0 else None
            for cam in cameras}

    @staticmethod
    def apply_camera_far_for_scene(camera, far_value, log_fn=None,
                                   keep_clip=False):
        """Set each attached imagePlane.depth to `far_value` (just
        beyond the farthest object) and camera.farClipPlane to
        `far_value + 1.0` (2 units beyond the farthest object, given
        the +1 padding baked into `far_value`). No-op on empty inputs.

        With ``keep_clip`` (Bypass Clipping Plane Ctrl) farClipPlane is
        not written, and the plate stops short of it so it is not
        clipped away.

        Both attributes are temporarily unlocked if the scene ships them
        locked (SynthEyes does) and re-locked afterwards.

        When ``log_fn`` is provided, logs:
        - the number of camera shapes / image planes located
        - any attribute that had to be unlocked, and any unlock failure
        - any setAttr exceptions (network/reference locks, etc.)
        - the actual final values of depth + farClipPlane (so the
          user can confirm the change took effect)
        """
        if not camera or far_value is None or not cmds.objExists(camera):
            return
        depth_value = float(far_value)
        clip_value = depth_value + 1.0
        cam_shapes = cmds.listRelatives(
            camera, shapes=True, type="camera") or []
        if not cam_shapes and log_fn:
            log_fn(
                "Auto-fit apply {}: no camera shape under transform; "
                "skipping.".format(camera))
        for cs in cam_shapes:
            # ---- farClipPlane ----
            fcp_attr = cs + ".farClipPlane"
            if keep_clip:
                clip_value = cmds.getAttr(fcp_attr)
                depth_value = min(
                    float(far_value), clip_value * BYPASS_PLATE_FAR_RATIO)
                if log_fn and depth_value < float(far_value):
                    log_fn(
                        "Clipping plane bypass {}: far clip {:.1f} is "
                        "short of the {:.1f} the plate needs; plate held "
                        "at {:.1f}.".format(
                            camera, clip_value, float(far_value),
                            depth_value))
            else:
                try:
                    fcp_locked = cmds.getAttr(fcp_attr, lock=True)
                except Exception:
                    fcp_locked = False
                # Temporarily unlock far clip so SynthEyes-exported locks
                # don't prevent the auto-fit from pushing the frustum
                # behind the geo. We re-lock to the original state once
                # the write lands.
                if fcp_locked:
                    try:
                        cmds.setAttr(fcp_attr, lock=False)
                        if log_fn:
                            log_fn(
                                "Auto-fit apply {}: {} was LOCKED; "
                                "temporarily unlocking to update.".format(
                                    camera, fcp_attr))
                    except Exception as exc:
                        if log_fn:
                            log_fn(
                                "Auto-fit apply {}: failed to unlock {}: "
                                "{}".format(camera, fcp_attr, exc))
                try:
                    cmds.setAttr(fcp_attr, clip_value)
                except Exception as exc:
                    if log_fn:
                        log_fn(
                            "Auto-fit apply {}: setAttr {} failed: "
                            "{}".format(camera, fcp_attr, exc))
                if fcp_locked:
                    try:
                        cmds.setAttr(fcp_attr, lock=True)
                    except Exception:
                        pass

            # ---- image planes ----
            try:
                ips = cmds.listConnections(
                    cs + ".imagePlane", type="imagePlane") or []
            except Exception as exc:
                ips = []
                if log_fn:
                    log_fn(
                        "Auto-fit apply {}: listConnections .imagePlane "
                        "failed: {}".format(camera, exc))
            if log_fn:
                log_fn(
                    "Auto-fit apply {}: camera shape {} -> {} image "
                    "plane(s).".format(camera, cs, len(ips)))
            for ip in ips:
                depth_attr = ip + ".depth"
                try:
                    ip_locked = cmds.getAttr(depth_attr, lock=True)
                except Exception:
                    ip_locked = False
                # Temporarily unlock the plate depth, same as the far clip
                # above: SynthEyes-exported scenes ship it locked, and
                # skipping it there left the plate in front of the sky dome
                # -- which is exactly the case the dome re-fit exists to
                # cure. Re-locked to the original state once the write
                # lands.
                if ip_locked:
                    try:
                        cmds.setAttr(depth_attr, lock=False)
                        if log_fn:
                            log_fn(
                                "Auto-fit apply {}: {} was LOCKED; "
                                "temporarily unlocking to update.".format(
                                    camera, depth_attr))
                    except Exception as exc:
                        if log_fn:
                            log_fn(
                                "Auto-fit apply {}: failed to unlock {}: "
                                "{}".format(camera, depth_attr, exc))
                try:
                    cmds.setAttr(depth_attr, depth_value)
                except Exception as exc:
                    if log_fn:
                        log_fn(
                            "Auto-fit apply {}: setAttr {} failed: "
                            "{}".format(camera, depth_attr, exc))
                if ip_locked:
                    try:
                        cmds.setAttr(depth_attr, lock=True)
                    except Exception:
                        pass

            # ---- read-back so the log shows real values ----
            if log_fn:
                try:
                    actual_fcp = cmds.getAttr(fcp_attr)
                except Exception:
                    actual_fcp = float("nan")
                ip_depths = []
                for ip in ips:
                    try:
                        ip_depths.append(cmds.getAttr(ip + ".depth"))
                    except Exception:
                        ip_depths.append(float("nan"))
                log_fn(
                    "Auto-fit apply {}: post-write farClipPlane={:.1f} "
                    "(target {:.1f}), image plane depth(s)={} "
                    "(target {:.1f})".format(
                        camera, actual_fcp, clip_value,
                        ["{:.1f}".format(d) for d in ip_depths],
                        depth_value))

    @staticmethod
    def _geo_camera_bounds(geo_nodes, camera, frames, log_fn=None):
        """World-space extent of the assigned geo plus the tracked
        camera's path over ``frames``.

        Shared by the witness pull-back framing and the skydome sizing so
        both enclose the same thing. Geo bounds need a timeline scrub
        (``exactWorldBoundingBox`` is not time-aware), so -- matching the
        far-fit -- geo is sampled only at start/mid/end and the timeline
        is restored. The camera path is read via ``worldMatrix`` at every
        frame (no scrub), so a geo-less call never touches the timeline.

        Returns ``None`` when neither geo shapes nor the camera resolve,
        otherwise a dict:
            center      (x, y, z) centre of the combined geo+camera AABB
            bbox        (xmin, ymin, zmin, xmax, ymax, zmax)
            geo_reach   max distance from center to any geo bbox corner
            cam_reach   max distance from center to any camera position
            plate_depth largest imagePlane.depth on the camera (0.0 if none)
        """
        shapes = Exporter._expand_to_renderable_shapes(
            geo_nodes, log_fn=log_fn)
        has_cam = bool(camera and cmds.objExists(camera))
        if not shapes and not has_cam:
            return None
        if not frames:
            frames = [cmds.currentTime(query=True)]

        # imagePlane.depth is a static plate setting, not animated; one
        # read of the largest depth across image planes is enough.
        plate_depth = 0.0
        if has_cam:
            for cs in (cmds.listRelatives(
                    camera, shapes=True, type="camera") or []):
                for ip in (cmds.listConnections(
                        cs + ".imagePlane", type="imagePlane") or []):
                    try:
                        plate_depth = max(
                            plate_depth, cmds.getAttr(ip + ".depth"))
                    except Exception:
                        pass

        geo_corners = []
        if shapes:
            geo_frames = sorted(set([frames[0],
                                     frames[len(frames) // 2],
                                     frames[-1]]))
            saved = cmds.currentTime(query=True)
            try:
                for f in geo_frames:
                    try:
                        cmds.currentTime(f, edit=True)
                    except Exception:
                        continue
                    fb_min = [float("inf")] * 3
                    fb_max = [float("-inf")] * 3
                    for s in shapes:
                        try:
                            bb = cmds.exactWorldBoundingBox(s)
                        except Exception:
                            continue
                        for i in range(3):
                            fb_min[i] = min(fb_min[i], bb[i])
                            fb_max[i] = max(fb_max[i], bb[i + 3])
                    if fb_min[0] != float("inf"):
                        for cx in (fb_min[0], fb_max[0]):
                            for cy in (fb_min[1], fb_max[1]):
                                for cz in (fb_min[2], fb_max[2]):
                                    geo_corners.append((cx, cy, cz))
            finally:
                try:
                    cmds.currentTime(saved, edit=True)
                except Exception:
                    pass

        cam_path = []
        if has_cam:
            # Only an AABB of the path is needed, so cap the samples:
            # each timed worldMatrix read DG-evaluates the camera's
            # whole parent/constraint chain, and a 1000+ frame shot
            # otherwise pays for every frame.
            cam_stride = max(1, len(frames) // 200)
            cam_frames = list(frames[::cam_stride])
            if cam_frames[-1] != frames[-1]:
                cam_frames.append(frames[-1])
            for f in cam_frames:
                m = cmds.getAttr(camera + ".worldMatrix", time=f)
                if m and isinstance(m[0], (list, tuple)):
                    m = m[0]
                cam_path.append((m[12], m[13], m[14]))

        pts = geo_corners + cam_path
        if not pts:
            return None
        bb_min = [min(p[i] for p in pts) for i in range(3)]
        bb_max = [max(p[i] for p in pts) for i in range(3)]
        center = tuple((bb_min[i] + bb_max[i]) / 2.0 for i in range(3))

        def _reach(points):
            r = 0.0
            for p in points:
                d = math.sqrt(sum((p[i] - center[i]) ** 2
                                  for i in range(3)))
                r = max(r, d)
            return r

        return {
            "center": center,
            "bbox": tuple(bb_min) + tuple(bb_max),
            "geo_reach": _reach(geo_corners),
            "cam_reach": _reach(cam_path),
            "plate_depth": plate_depth,
        }

    @staticmethod
    def _iter_surface_transforms():
        """Yield ``(transform_fullpath, lowercased_short_name)`` for every
        non-intermediate mesh / NURBS surface in the scene, each transform
        once. Shared by the sky-dome name matchers."""
        seen = set()
        # noIntermediate filters at ls level -- no per-shape getAttr.
        for shp in cmds.ls(type=("mesh", "nurbsSurface"), long=True,
                           noIntermediate=True) or []:
            xform = shp.rsplit("|", 1)[0]
            if not xform:
                continue
            if xform in seen:
                continue
            seen.add(xform)
            short = xform.rsplit("|", 1)[-1].rsplit(":", 1)[-1].lower()
            yield xform, short

    @staticmethod
    def _find_skydomes():
        """Return transforms whose short name is an unambiguous sky
        sphere/dome (a SKYDOME_NAME_KEYWORDS match). Picks up both an
        artist's clearly named dome and any EG_skydome from a prior run
        (so the caller can reuse it)."""
        return [x for x, short in Exporter._iter_surface_transforms()
                if any(kw in short for kw in SKYDOME_NAME_KEYWORDS)]

    @staticmethod
    def _find_eg_skydomes():
        """Return only the domes THIS tool built (an exact SKYDOME_NAME
        match), never an artist's own. Used where our dome gets special
        handling -- shown in the playblast, dropped when the feature is
        switched off."""
        return [d for d in Exporter._find_skydomes()
                if d.rsplit("|", 1)[-1].rsplit(":", 1)[-1] == SKYDOME_NAME]

    @staticmethod
    def _find_tracking_markers():
        """Return the topmost transforms that are (or contain) tracking-
        marker geo -- SynthEyes chisels, tracker pyramids and the like.

        Scene-wide, mirroring _find_skydomes: markers are reference junk
        wherever they live, and scoping the match to the user's assigned
        geo meant markers sitting OUTSIDE it were never hidden from the
        witness render and never dropped from the standoff. Every
        ancestor segment of each surface's DAG path is tested, and the
        HIGHEST match is returned, so a whole marker group goes away in
        one setAttr instead of one per chisel.
        """
        out = []
        for xform, _short in Exporter._iter_surface_transforms():
            segs = xform.split("|")
            for i, seg in enumerate(segs):
                if not seg:
                    continue
                short = seg.rsplit(":", 1)[-1].lower()
                if any(kw in short for kw in TRACKING_MARKER_KEYWORDS):
                    node = "|".join(segs[:i + 1])
                    if node and node not in out:
                        out.append(node)
                    break
        return out

    @staticmethod
    def _find_skydome_candidates():
        """Return transforms whose short name only hints at a sky dome --
        it contains a SKYDOME_AMBIGUOUS_KEYWORDS keyword but not a
        definite one -- so the caller can confirm with the user before
        treating them as one. Returns nothing while that keyword list is
        empty, i.e. while every dome-ish name is definite."""
        out = []
        for x, short in Exporter._iter_surface_transforms():
            if any(kw in short for kw in SKYDOME_NAME_KEYWORDS):
                continue
            if any(kw in short for kw in SKYDOME_AMBIGUOUS_KEYWORDS):
                out.append(x)
        return out

    @staticmethod
    def _create_skydome(center, radius):
        """Build an inward-facing sky DOME named SKYDOME_NAME centred on
        *center* with *radius*, keeping Maya's default lambert. Most of the
        lower (-Y) half of the sphere is removed, normals are reversed so
        the interior faces the tracked camera, and history is deleted so
        the exported node is clean. Returns the transform.

        The cut is SKYDOME_GROUND_SKIRT below the equator rather than on
        it, so callers that put *center* on the ground get a rim buried
        under the ground plane instead of a seam resting on it."""
        dome = cmds.polySphere(
            radius=radius,
            subdivisionsX=SKYDOME_SUBDIV,
            subdivisionsY=SKYDOME_SUBDIV,
            name=SKYDOME_NAME)[0]
        # Drop the bottom of the sphere so the dome is an open shell. The
        # sphere is still at the origin, so local y IS the height above the
        # equator here. Faces come in horizontal rings, so cutting at
        # whole faces (drop one whose top -- bbox ymax -- is at or below
        # the cut) leaves a clean, level rim on a ring boundary at or just
        # below the cut height.
        cut = -abs(radius) * SKYDOME_GROUND_SKIRT - 1e-4
        lower = [
            f for f in (cmds.ls(dome + ".f[*]", flatten=True) or [])
            if cmds.xform(f, query=True, boundingBox=True,
                          worldSpace=True)[4] <= cut]
        if lower:
            cmds.delete(lower)
        for axis, value in zip("XYZ", center):
            cmds.setAttr(dome + ".translate" + axis, value)
        # normalMode 0 reverses the normals, flipping the dome inward.
        cmds.polyNormal(dome, normalMode=0, ch=False)
        cmds.delete(dome, constructionHistory=True)
        # Draw the dome as wireframe only -- a per-object drawing override
        # (overrideShading off), the same idiom as the witness ground
        # plane. The playblast is a viewport capture, so this is what puts
        # a backdrop GRID in the main-camera playblast instead of a solid
        # shell that fills the frame. (The qc-cam pass hides domes
        # outright.) Display-only: the exported geometry is untouched,
        # and other DCCs ignore it.
        for shape in (cmds.listRelatives(
                dome, shapes=True, fullPath=True) or []):
            try:
                cmds.setAttr(shape + ".overrideEnabled", 1)
                cmds.setAttr(shape + ".overrideShading", 0)
            except Exception:
                pass
        return dome

    @staticmethod
    def _apply_qc_background():
        """Force Maya's factory blue-grey gradient behind a QC render.

        The viewport background is a global user PREFERENCE, not scene
        state, so the caller must hand the return value back to
        ``_restore_qc_background`` in a finally. Returns the previous
        ``(top, bottom, gradient)`` or None if it could not be read or
        applied (in which case there is nothing to restore).
        """
        try:
            top = cmds.displayRGBColor("backgroundTop", query=True)
            bottom = cmds.displayRGBColor("backgroundBottom", query=True)
            gradient = cmds.displayPref(query=True, displayGradient=True)
        except Exception:
            return None
        # Maya returns None for these with no UI session (batch /
        # standalone). With no readable original there is nothing to put
        # back afterwards, so leave the background alone rather than
        # strand the artist on our blue.
        if not (top and len(top) >= 3 and bottom and len(bottom) >= 3):
            return None
        saved = (top, bottom, gradient)
        try:
            cmds.displayRGBColor("backgroundTop", *QC_BACKGROUND_TOP)
            cmds.displayRGBColor("backgroundBottom", *QC_BACKGROUND_BOTTOM)
            cmds.displayPref(displayGradient=True)
        except Exception:
            Exporter._restore_qc_background(saved)
            return None
        return saved

    @staticmethod
    def _restore_qc_background(saved):
        """Put the viewport background back as _apply_qc_background found
        it. A no-op when *saved* is None."""
        if not saved:
            return
        top, bottom, gradient = saved
        try:
            cmds.displayRGBColor("backgroundTop", *top)
            cmds.displayRGBColor("backgroundBottom", *bottom)
            cmds.displayPref(displayGradient=gradient)
        except Exception:
            pass

    @staticmethod
    def _plate_name_from_path(path):
        """Return the plate's basename with directory, frame-padding
        token, and extension stripped.

        Examples::
            '/foo/SHOT_pl01_raw_v01_%04d.exr' -> 'SHOT_pl01_raw_v01'
            '/foo/SHOT_pl01_raw_v01.####.exr' -> 'SHOT_pl01_raw_v01'
            '/foo/SHOT_pl01_cam_v02.mp4'      -> 'SHOT_pl01_cam_v02'
        """
        if not path:
            return ""
        stem, _ = os.path.splitext(os.path.basename(path))
        # Strip trailing padding tokens: _%04d, .####, _####, .%04d, etc.
        stem = re.sub(r'[._]?%\d+d$', '', stem)
        stem = re.sub(r'[._]?#+$', '', stem)
        return stem

    @staticmethod
    def _get_image_plane_transforms(camera):
        """Return transform nodes for image planes connected to *camera*.

        Returns an empty list on failure or if no image planes exist.
        """
        try:
            cam_shapes = cmds.listRelatives(
                camera, shapes=True, type="camera") or []
            if not cam_shapes:
                return []
            img_planes = cmds.listConnections(
                cam_shapes[0] + ".imagePlane", type="imagePlane") or []
            transforms = []
            for ip in img_planes:
                parents = cmds.listRelatives(ip, parent=True) or []
                if parents:
                    transforms.append(parents[0])
            return transforms
        except Exception:
            return []

    @staticmethod
    def _world_matrix_to_ae(node, ae_scale, comp_cx, comp_cy,
                            time=None):
        """Convert a Maya node's world-space transform to AE position + rotation.

        Position, rotation and scale all come from the world matrix,
        so a layer lands where Maya shows the node however its parents
        are placed. (Rotation used to come from the local matrix to
        drop a SynthEyes Z-up group; that only agreed with the world
        positions when no parent was rotated, and turned the camera
        and meshes against their own positions when one was.)

        When *time* is given the matrix is read with a timed getAttr,
        which evaluates only this node's chain -- no timeline scrub,
        no whole-scene evaluation, no viewport redraw.

        Returns:
            tuple: ((x, y, z), (rx_deg, ry_deg, rz_deg), (sx, sy, sz))
        """
        if time is None:
            m = cmds.xform(
                node, query=True, worldSpace=True, matrix=True)
        else:
            m = cmds.getAttr(node + ".worldMatrix", time=time)
            if m and isinstance(m[0], (list, tuple)):
                m = m[0]

        # Position from world matrix translation (row 3, Maya
        # row-major). Matrices are in centimeters and ae_scale is per
        # UI unit, so convert (a meters scene was 100x too far out).
        k = ae_scale / Exporter._cm_per_ui_unit()
        x_ae = m[12] * k + comp_cx
        y_ae = -m[13] * k + comp_cy
        z_ae = -m[14] * k

        # World-space scale from world matrix row magnitudes
        sx = math.sqrt(m[0] ** 2 + m[1] ** 2 + m[2] ** 2)
        sy = math.sqrt(m[4] ** 2 + m[5] ** 2 + m[6] ** 2)
        sz = math.sqrt(m[8] ** 2 + m[9] ** 2 + m[10] ** 2)
        rows = []
        for i, length in enumerate((sx, sy, sz)):
            length = length if length > 1e-9 else 1.0
            rows.append([m[4 * i + j] / length for j in range(3)])

        return (x_ae, y_ae, z_ae), Exporter._ae_euler_from_rows(rows), \
            (sx, sy, sz)

    @staticmethod
    def _ae_euler_from_rows(rows):
        """AE rotation X/Y/Z in degrees for a Maya rotation given as its
        three normalized rows (the local X, Y, Z axes in world space,
        Maya's row-major layout)."""
        (r00, r01, r02), (r10, r11, r12), (r20, r21, r22) = rows

        # Apply coordinate transform T * R * T  (T = diag(1, -1, -1))
        # TRT_row = [[r00, -r01, -r02], [-r10, r11, r12], [-r20, r21, r22]]
        # R_ae_col = transpose(TRT_row):
        #   [[r00, -r10, -r20], [-r01, r11, r21], [-r02, r12, r22]]
        #
        # AE applies rotation as Rx * Ry * Rz (intrinsic XYZ).
        # Decompose R_ae_col as Rx(a)*Ry(b)*Rz(g):
        #   R[0][2] = sin(b)  = -r20  -> b = asin(-r20)
        #   R[1][2] = -sa*cb  =  r21  -> a = atan2(-r21, r22)
        #   R[0][1] = -cb*sg  = -r10  -> g = atan2( r10, r00)
        ry_ae = math.asin(max(-1.0, min(1.0, -r20)))
        cos_ry = math.cos(ry_ae)
        if abs(cos_ry) > 1e-6:
            rx_ae = math.atan2(-r21, r22)
            rz_ae = math.atan2(r10, r00)
        else:
            rx_ae = 0.0
            rz_ae = math.atan2(-r01, r11)

        return (math.degrees(rx_ae), math.degrees(ry_ae),
                math.degrees(rz_ae))

    @staticmethod
    def _continuous_euler(prev, rot):
        """The AE rotation equal to *rot* that keys smoothly after
        *prev* (both X/Y/Z degrees).

        Each frame is decomposed on its own, so angles wrap at +-180 and
        can switch to the other equivalent triple (x+180, 180-y, z+180);
        keyed as-is, After Effects spins the layer the long way round
        between those frames. Both triples are shifted by whole turns
        to sit nearest *prev* and the closer one is used.
        """
        if prev is None:
            return rot
        a, b, g = rot
        best = None
        for cand in ((a, b, g), (a + 180.0, 180.0 - b, g + 180.0)):
            shifted = tuple(
                v + 360.0 * round((p - v) / 360.0)
                for v, p in zip(cand, prev))
            dist = sum(abs(v - p) for v, p in zip(shifted, prev))
            if best is None or dist < best[0]:
                best = (dist, shifted)
        return best[1]

    # --- JSX Camera ---

    def _jsx_camera(self, camera, start_frame, end_frame, fps,
                    comp_width, comp_height, ae_scale):
        """Generate JSX lines for a camera with per-frame keyframes."""
        jsx = []
        shapes = cmds.listRelatives(camera, shapes=True, type="camera") or []
        if not shapes:
            self.log("JSX failed  -- camera has no shape node.")
            return jsx
        cam_shape = shapes[0]

        # AE zoom is the camera-to-film distance in comp pixels, along
        # whichever film axis Maya fits to the frame (filmFit): the
        # horizontal aperture against the comp width, or the vertical
        # one against its height.
        h_aperture_mm = cmds.getAttr(
            cam_shape + ".horizontalFilmAperture") * 25.4
        v_aperture_mm = cmds.getAttr(
            cam_shape + ".verticalFilmAperture") * 25.4
        film_fit = cmds.getAttr(cam_shape + ".filmFit")
        res_aspect = comp_width / float(comp_height)
        film_aspect = h_aperture_mm / v_aperture_mm
        if film_fit == 2:          # Vertical
            fit_horizontal = False
        elif film_fit == 0:        # Fill
            fit_horizontal = res_aspect >= film_aspect
        elif film_fit == 3:        # Overscan
            fit_horizontal = res_aspect < film_aspect
        else:                      # Horizontal
            fit_horizontal = True
        if fit_horizontal:
            zoom_px, zoom_aperture_mm = comp_width, h_aperture_mm
        else:
            zoom_px, zoom_aperture_mm = comp_height, v_aperture_mm
        # An AE camera has no film offset or anamorphic squeeze.
        squeeze = cmds.getAttr(cam_shape + ".lensSqueezeRatio")
        offset = (cmds.getAttr(cam_shape + ".horizontalFilmOffset"),
                  cmds.getAttr(cam_shape + ".verticalFilmOffset"))
        if abs(squeeze - 1.0) > 1e-6 or any(
                abs(o) > 1e-6 for o in offset):
            self.log("JSX: camera has a film offset or lens squeeze "
                     "that After Effects can't reproduce. See Script "
                     "Editor.")
            sys.stderr.write(
                LOG_PREFIX + " JSX camera {}: lensSqueezeRatio={}, "
                "film offset={} are not carried into AE.\n".format(
                    camera, squeeze, offset))

        layer_var = "camera_{}".format(self._sanitize_jsx_var(camera))
        layer_name = self._escape_jsx_string(camera)

        comp_cx = comp_width / 2.0
        comp_cy = comp_height / 2.0

        jsx.append("var {var} = comp.layers.addCamera('{name}', [0, 0]);".format(
            var=layer_var, name=layer_name))
        jsx.append("{}.autoOrient = AutoOrientType.NO_AUTO_ORIENT;".format(layer_var))
        jsx.append("")
        jsx.append("var timesArray = new Array();")
        jsx.append("var posArray = new Array();")
        jsx.append("var rotXArray = new Array();")
        jsx.append("var rotYArray = new Array();")
        jsx.append("var rotZArray = new Array();")
        jsx.append("var zoomArray = new Array();")

        # Timed reads evaluate only the camera's own chain -- no
        # timeline scrub / whole-scene eval per frame.  Static lens
        # (no incoming connection) needs just one focalLength read.
        fl_animated = bool(cmds.listConnections(
            cam_shape + ".focalLength", source=True,
            destination=False))
        static_focal = (None if fl_animated
                        else cmds.getAttr(cam_shape + ".focalLength"))
        rot = None
        for frame in range(int(start_frame), int(end_frame) + 1):
            pos, frame_rot, _ = self._world_matrix_to_ae(
                camera, ae_scale, comp_cx, comp_cy, time=frame
            )
            rot = self._continuous_euler(rot, frame_rot)

            if fl_animated:
                focal_length = cmds.getAttr(
                    cam_shape + ".focalLength", time=frame)
            else:
                focal_length = static_focal
            ae_zoom = focal_length * zoom_px / zoom_aperture_mm

            time_sec = (frame - start_frame) / fps

            jsx.append("timesArray.push({:.10f});".format(time_sec))
            jsx.append("posArray.push([{:.10f}, {:.10f}, {:.10f}]);".format(
                pos[0], pos[1], pos[2]))
            jsx.append("rotXArray.push({:.10f});".format(rot[0]))
            jsx.append("rotYArray.push({:.10f});".format(rot[1]))
            jsx.append("rotZArray.push({:.10f});".format(rot[2]))
            jsx.append("zoomArray.push({:.10f});".format(ae_zoom))

        jsx.append("")
        jsx.append("{v}.position.setValuesAtTimes(timesArray, posArray);".format(v=layer_var))
        jsx.append("{v}.rotationX.setValuesAtTimes(timesArray, rotXArray);".format(v=layer_var))
        jsx.append("{v}.rotationY.setValuesAtTimes(timesArray, rotYArray);".format(v=layer_var))
        jsx.append("{v}.rotationZ.setValuesAtTimes(timesArray, rotZArray);".format(v=layer_var))
        jsx.append("{v}.zoom.setValuesAtTimes(timesArray, zoomArray);".format(v=layer_var))
        jsx.append("")
        return jsx

    # --- Mesh Warp Preset Helpers (STMap → AE .ffx) ---

    # EXR reading: Pure-Python reader using struct + zlib + numpy.
    # Maya 2025+ ships numpy but NOT Python bindings for OpenEXR or
    # OpenImageIO.  MImage.floatPixels() causes access violations on
    # Windows.  This reader handles ZIP/ZIPS-compressed scanline EXRs
    # with float32 or half channels  -- the standard format for STMaps.

    @staticmethod
    def _read_stmap_pixels(stmap_path):
        """Read a 32-bit EXR STMap and return (width, height, pixels).

        Returns a numpy array of shape (height, width, 2) holding
        the float32 R and G (u/v) channels.  Row 0 = top of image
        (standard EXR scanline order, matching screen space).
        Uses only stdlib (struct, zlib) and numpy.
        """
        pixels = Exporter._read_exr_float(stmap_path)
        h, w = pixels.shape[0], pixels.shape[1]
        return w, h, pixels

    @staticmethod
    def _read_exr_dimensions(path):
        """Read just the displayWindow (the format; the dataWindow can
        be a bbox or overscan) from an EXR header and return
        (width, height). Returns None on any failure.

        Lightweight: parses only enough of the header to find the
        displayWindow attribute, then stops -- no decompression, no
        scanline read.
        """
        if not path or not os.path.isfile(path):
            return None
        try:
            # 64 KB: headers with big channel lists / metadata can
            # push the window attributes past 4 KB, which silently
            # returned None.
            with open(path, "rb") as f:
                head = f.read(65536)
            magic = head[:4]
            if magic != b"\x76\x2f\x31\x01":
                return None  # not an EXR
            pos = 8
            while pos < len(head):
                end = head.index(b"\x00", pos)
                attr_name = head[pos:end].decode("ascii", errors="replace")
                pos = end + 1
                if not attr_name:
                    break
                end = head.index(b"\x00", pos)
                pos = end + 1  # skip type name
                attr_size = struct.unpack("<I", head[pos:pos + 4])[0]
                pos += 4
                attr_data = head[pos:pos + attr_size]
                pos += attr_size
                if attr_name == "displayWindow" and len(attr_data) >= 16:
                    x1, y1, x2, y2 = struct.unpack("<iiii", attr_data[:16])
                    return (x2 - x1 + 1, y2 - y1 + 1)
            return None
        except Exception:
            return None

    @staticmethod
    def _read_exr_float(path):
        """Minimal OpenEXR reader for scanline float/half EXRs.

        Supports single-part scanline files with uncompressed, ZIP
        (16-line), and ZIPS (1-line) compression.  Returns numpy
        (H, W, 2) float32 array with u (R) in channel 0 and v (G) in
        channel 1, covering the displayWindow: pixels stored outside
        it are dropped and any part of it with no stored pixels
        repeats the nearest edge, so normalized coordinates always
        mean the image's format.
        """
        import zlib

        # Read in 1 MB chunks rather than a single f.read().  On Windows,
        # slurping a whole multi-MB file over a slow/unreliable network
        # share (SMB, OneDrive hydration, etc.) can return
        # OSError [Errno 22] Invalid argument when an underlying request
        # stalls or times out.  Chunked reads are retried transparently
        # by the SMB client and survive flaky links.
        chunks = []
        with open(path, 'rb') as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
        data = b''.join(chunks)

        # Version field flags: tiled (0x200), deep (0x800) and
        # multi-part (0x1000) files lay their data out differently and
        # would decode as garbage here.
        flags = struct.unpack('<I', data[4:8])[0]
        layout = [name for bit, name in ((0x200, "tiled"),
                                         (0x800, "deep"),
                                         (0x1000, "multi-part"))
                  if flags & bit]
        if layout:
            raise RuntimeError(
                "Unsupported EXR layout ({}): {}.\n"
                "STMap EXRs must be single-part scanline files. "
                "Re-export as scanline.".format(
                    ", ".join(layout), os.path.basename(path)))

        pos = 8  # skip magic + version

        # --- Parse header ---
        channels = []  # [(name, pixel_type, x_sampling, y_sampling)]
        compression = 0
        data_window = (0, 0, 0, 0)
        display_window = None

        while True:
            # Attribute name
            end = data.index(b'\x00', pos)
            attr_name = data[pos:end].decode('ascii')
            pos = end + 1
            if not attr_name:
                break  # end of header

            # Type name
            end = data.index(b'\x00', pos)
            attr_type = data[pos:end].decode('ascii')
            pos = end + 1

            # Size + value
            attr_size = struct.unpack('<I', data[pos:pos + 4])[0]
            pos += 4
            attr_data = data[pos:pos + attr_size]
            pos += attr_size

            if attr_name == 'channels':
                cp = 0
                while cp < len(attr_data) - 1:
                    ne = attr_data.index(b'\x00', cp)
                    ch_name = attr_data[cp:ne].decode('ascii')
                    cp = ne + 1
                    if not ch_name:
                        break
                    ptype = struct.unpack('<I', attr_data[cp:cp + 4])[0]
                    cp += 4
                    # pLinear(1) + reserved(3) + xSampling(4) + ySampling(4)
                    cp += 12
                    channels.append((ch_name, ptype))
            elif attr_name == 'compression':
                compression = attr_data[0]
            elif attr_name == 'dataWindow':
                data_window = struct.unpack('<iiii', attr_data)
            elif attr_name == 'displayWindow':
                display_window = struct.unpack('<iiii', attr_data)

        x1, y1, x2, y2 = data_window
        w = x2 - x1 + 1
        h = y2 - y1 + 1

        # Channel byte sizes (0=uint32, 1=half, 2=float)
        bpc = {0: 4, 1: 2, 2: 4}
        bytes_per_pixel = sum(bpc[ch[1]] for ch in channels)

        # Determine scanlines per chunk
        if compression == 0:    # none
            lines_per_chunk = 1
        elif compression == 2:  # zips
            lines_per_chunk = 1
        elif compression == 3:  # zip
            lines_per_chunk = 16
        else:
            comp_names = {0: 'none', 1: 'rle', 2: 'zips', 3: 'zip',
                          4: 'piz', 5: 'pxr24', 6: 'b44', 7: 'b44a',
                          8: 'dwaa', 9: 'dwab'}
            raise RuntimeError(
                "Unsupported EXR compression: {} ({}).\n"
                "STMap EXRs should use ZIP compression. "
                "Re-export with 'Zip (16 scanlines)'.".format(
                    compression,
                    comp_names.get(compression, 'unknown')))

        num_chunks = (h + lines_per_chunk - 1) // lines_per_chunk

        # Read scanline offset table
        offsets = []
        for _ in range(num_chunks):
            offsets.append(struct.unpack('<Q', data[pos:pos + 8])[0])
            pos += 8

        # Find u and v by name (channels are stored alphabetically in
        # EXR, e.g. B, G, R): R/G, or u/v, also inside a layer
        # ("stmap.R"). Falling back to the first two channels read B
        # and A, or a depth channel, as the map.
        def _find_channel(names):
            for i, ch in enumerate(channels):
                if ch[0].rsplit(".", 1)[-1] in names:
                    return i
            return None
        r_idx = _find_channel(("R", "r", "u", "U"))
        g_idx = _find_channel(("G", "g", "v", "V"))
        if r_idx is None or g_idx is None:
            raise RuntimeError(
                "STMap EXR has no R/G (or u/v) channels: {} has {}."
                .format(os.path.basename(path),
                        ", ".join(ch[0] for ch in channels) or "none"))

        # Allocate output: only R and G are ever consumed (STMap
        # u/v), so 2 channels -- a 4K RGBA float32 buffer would waste
        # ~70 MB per STMap.
        pixels = np.zeros((h, w, 2), dtype=np.float32)

        # Fast path precondition: every channel shares one pixel
        # type (the overwhelmingly common case for STMaps), so a
        # whole chunk can be decoded with one reshape instead of
        # per-line, per-channel byte slices.
        ptype_set = set(ch[1] for ch in channels)
        uniform_dtype = None
        if len(ptype_set) == 1:
            uniform_dtype = {0: '<u4', 1: '<f2', 2: '<f4'}[
                ptype_set.pop()]

        for chunk_i in range(num_chunks):
            off = offsets[chunk_i]
            # y_coord(4) + pixel_data_size(4)
            y_start = struct.unpack('<i', data[off:off + 4])[0] - y1
            chunk_size = struct.unpack('<I', data[off + 4:off + 8])[0]
            raw = data[off + 8:off + 8 + chunk_size]

            n_lines = min(lines_per_chunk, h - y_start)
            expected = n_lines * w * bytes_per_pixel

            if compression in (2, 3) and len(raw) < expected:
                raw = zlib.decompress(raw)
                # Undo predictor (delta decode with -128 bias)
                arr = np.frombuffer(raw, dtype=np.uint8).copy()
                arr[1:] -= np.uint8(128)
                arr = np.cumsum(arr, dtype=np.uint8)
                # Undo byte interleave (even/odd split)
                half = (len(arr) + 1) // 2
                tmp = np.empty_like(arr)
                tmp[0::2] = arr[:half]
                tmp[1::2] = arr[half:]
                raw = tmp.tobytes()

            # EXR stores channels interleaved per-scanline:
            # for each scanline: [ch0_pixels][ch1_pixels][ch2_pixels]...
            if uniform_dtype is not None and len(raw) >= expected:
                block = np.frombuffer(
                    raw, dtype=uniform_dtype,
                    count=n_lines * len(channels) * w).reshape(
                        n_lines, len(channels), w)
                pixels[y_start:y_start + n_lines, :, 0] = (
                    block[:, r_idx, :])
                pixels[y_start:y_start + n_lines, :, 1] = (
                    block[:, g_idx, :])
                continue
            line_bytes = w * bytes_per_pixel
            for ln in range(n_lines):
                y_row = y_start + ln
                if y_row >= h:
                    break
                line_start = ln * line_bytes
                ch_offset = 0
                for ci, (ch_name, ptype) in enumerate(channels):
                    ch_bpc = bpc[ptype]
                    ch_data = raw[line_start + ch_offset:
                                  line_start + ch_offset + w * ch_bpc]
                    ch_offset += w * ch_bpc

                    if ci == r_idx:
                        out_ch = 0
                    elif ci == g_idx:
                        out_ch = 1
                    else:
                        continue

                    if ptype == 2:  # float32
                        vals = np.frombuffer(ch_data, dtype='<f4')
                    elif ptype == 1:  # half
                        vals = np.frombuffer(
                            ch_data, dtype='<f2').astype(np.float32)
                    else:  # uint32
                        vals = np.frombuffer(
                            ch_data, dtype='<u4').astype(np.float32)
                    pixels[y_row, :len(vals), out_ch] = vals

        if display_window and display_window != tuple(data_window):
            dx1, dy1, dx2, dy2 = display_window
            # Edge-pad the stored pixels out to cover the display
            # window, then cut the display window out of them.
            pad = ((max(0, y1 - dy1), max(0, dy2 - y2)),
                   (max(0, x1 - dx1), max(0, dx2 - x2)),
                   (0, 0))
            if any(a or b for a, b in pad[:2]):
                pixels = np.pad(pixels, pad, mode="edge")
            ox, oy = min(x1, dx1), min(y1, dy1)
            pixels = np.ascontiguousarray(
                pixels[dy1 - oy:dy2 - oy + 1, dx1 - ox:dx2 - ox + 1])

        return pixels

    @staticmethod
    def _sample_stmap(pixels, img_w, img_h, norm_x, norm_y):
        """Sample the STMap at normalized (0-1) coordinates.

        Returns (u, v) from the R and G channels using bilinear
        interpolation.  Coordinates outside [0,1] are clamped.
        ``pixels`` is a numpy array of shape (height, width, 2).

        Pixel centers sit at (i + 0.5) / size, the STMap convention
        (an identity map stores exactly that), so a normalized
        coordinate is pixel position norm * size - 0.5.
        """
        fx = max(0.0, min(norm_x * img_w - 0.5, img_w - 1.001))
        fy = max(0.0, min(norm_y * img_h - 0.5, img_h - 1.001))
        ix = int(fx)
        iy = int(fy)
        dx = fx - ix
        dy = fy - iy
        ix1 = min(ix + 1, img_w - 1)
        iy1 = min(iy + 1, img_h - 1)

        # pixels row 0 = top of image (EXR scanline order)
        p00 = pixels[iy, ix]
        p10 = pixels[iy, ix1]
        p01 = pixels[iy1, ix]
        p11 = pixels[iy1, ix1]
        w00 = (1 - dx) * (1 - dy)
        w10 = dx * (1 - dy)
        w01 = (1 - dx) * dy
        w11 = dx * dy
        u = float(p00[0] * w00 + p10[0] * w10 + p01[0] * w01 + p11[0] * w11)
        v = float(p00[1] * w00 + p10[1] * w10 + p01[1] * w01 + p11[1] * w11)
        return u, v

    @staticmethod
    def _build_stmap_grid(pixels, img_w, img_h, grid_res,
                          overscan_x=0.0, overscan_y=0.0):
        """Sample an (grid_res+1) x (grid_res+1) grid from an STMap.

        Returns a 2D list where each entry is:
            [src_x, src_y, dst_x, dst_y, sample_x, sample_y]
        src/dst are in unit-space [0,1].  sample_x/y are the actual
        STMap coordinates used (may extend beyond [0,1] with overscan)
        and are stored for Jacobian computation.
        """
        grid = []
        for y in range(grid_res + 1):
            row = []
            for x in range(grid_res + 1):
                src_x = x / float(grid_res)
                src_y = y / float(grid_res)
                if overscan_x or overscan_y:
                    sample_x = -overscan_x + src_x * (overscan_x * 2 + 1.0)
                    sample_y = -overscan_y + src_y * (overscan_y * 2 + 1.0)
                else:
                    sample_x = src_x
                    sample_y = src_y
                dst_x, dst_y = Exporter._sample_stmap(
                    pixels, img_w, img_h, sample_x, sample_y)
                if overscan_x or overscan_y:
                    dst_x = (dst_x + overscan_x) / (overscan_x * 2 + 1.0)
                    dst_y = (dst_y + overscan_y) / (overscan_y * 2 + 1.0)
                row.append([src_x, src_y, dst_x, dst_y, sample_x, sample_y])
            grid.append(row)

        # Extrapolate border points from interior.  STMap edge pixels
        # are often clipped or invalid (lens models don't cover the
        # full frame boundary), causing all border anchors to collapse
        # to a single point.  Linear extrapolation from the two nearest
        # interior points gives correct edge behavior.  With overscan,
        # every ring that samples outside the map was clamped to its
        # edge, not just the outermost: all of them are extrapolated.
        n = grid_res + 1

        def _outside(samples):
            lo = max(1, sum(1 for t in samples if t < 0.0))
            hi = max(1, sum(1 for t in samples if t > 1.0))
            # Keep at least two real samples to extrapolate from.
            while lo + hi > n - 2:
                if lo >= hi:
                    lo -= 1
                else:
                    hi -= 1
            return lo, hi

        lo_x, hi_x = _outside([grid[0][x][4] for x in range(n)])
        lo_y, hi_y = _outside([grid[y][0][5] for y in range(n)])
        # Left / right columns for interior rows first
        for y in range(lo_y, n - hi_y):
            for idx in (2, 3):  # dst_x, dst_y
                for x in range(lo_x - 1, -1, -1):
                    grid[y][x][idx] = (2 * grid[y][x + 1][idx]
                                       - grid[y][x + 2][idx])
                for x in range(n - hi_x, n):
                    grid[y][x][idx] = (2 * grid[y][x - 1][idx]
                                       - grid[y][x - 2][idx])
        # Top / bottom rows for all columns (uses already-fixed edges)
        for x in range(n):
            for idx in (2, 3):
                for y in range(lo_y - 1, -1, -1):
                    grid[y][x][idx] = (2 * grid[y + 1][x][idx]
                                       - grid[y + 2][x][idx])
                for y in range(n - hi_y, n):
                    grid[y][x][idx] = (2 * grid[y - 1][x][idx]
                                       - grid[y - 2][x][idx])

        return grid

    # --- .ffx Binary Preset Writer ---

    @staticmethod
    def _ae_fib(frames):
        """Compute Fibonacci-based timing values required by AE preset format."""
        v1, v2 = 0, 1
        while 4 * (v2 - 1) < int(frames):
            v1, v2 = v2, v1 + v2
        return v2 - 1, 4 * (v2 - 1)

    @staticmethod
    def _ffx_main_chunks():
        """Return the static .ffx skeleton blob (reverse-engineered from AE)."""
        return bytearray([0x52,0x49,0x46,0x58,0x00,0x00,0x40,0x94,0x46,0x61,0x46,0x58,0x68,0x65,0x61,0x64,0x00,0x00,0x00,0x10,0x00,0x00,0x00,0x03,0x00,0x00,0x00,0x4a,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x40,0x70,0x62,0x65,0x73,0x63,0x62,0x65,0x73,0x6f,0x00,0x00,0x00,0x38,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x00,0x00,0x00,0x64,0x00,0x00,0x19,0x00,0x00,0x00,0x00,0x00,0x00,0x0a,0x00,0x04,0x2b,0x0a,0x00,0x04,0x2b,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0xff,0xff,0xff,0xff,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0xac,0x74,0x64,0x73,0x70,0x74,0x64,0x6f,0x74,0x00,0x00,0x00,0x04,0xff,0xff,0xff,0xff,0x74,0x64,0x70,0x6c,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x02,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0x40,0x74,0x64,0x73,0x69,0x74,0x64,0x69,0x78,0x00,0x00,0x00,0x04,0xff,0xff,0xff,0xff,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x45,0x66,0x66,0x65,0x63,0x74,0x20,0x50,0x61,0x72,0x61,0x64,0x65,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0x40,0x74,0x64,0x73,0x69,0x74,0x64,0x69,0x78,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x73,0x6e,0x00,0x00,0x00,0x0a,0x4d,0x65,0x73,0x68,0x20,0x57,0x61,0x72,0x70,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0x64,0x74,0x64,0x73,0x70,0x74,0x64,0x6f,0x74,0x00,0x00,0x00,0x04,0xff,0xff,0xff,0xff,0x74,0x64,0x70,0x6c,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x01,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0x40,0x74,0x64,0x73,0x69,0x74,0x64,0x69,0x78,0x00,0x00,0x00,0x04,0xff,0xff,0xff,0xff,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x45,0x6e,0x64,0x20,0x6f,0x66,0x20,0x70,0x61,0x74,0x68,0x20,0x73,0x65,0x6e,0x74,0x69,0x6e,0x65,0x6c,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x3e,0xf2,0x73,0x73,0x70,0x63,0x66,0x6e,0x61,0x6d,0x00,0x00,0x00,0x30,0x4d,0x65,0x73,0x68,0x20,0x57,0x61,0x72,0x70,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x04,0xc8,0x70,0x61,0x72,0x54,0x70,0x61,0x72,0x6e,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x05,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x30,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x70,0x61,0x72,0x64,0x00,0x00,0x00,0x94,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x02,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x0d,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0xff,0xff,0xff,0xff,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x31,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x70,0x61,0x72,0x64,0x00,0x00,0x00,0x94,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x52,0x6f,0x77,0x73,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x02,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x07,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x1f,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x1f,0x00,0x00,0x00,0x07,0x00,0x00,0x00,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x32,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x70,0x61,0x72,0x64,0x00,0x00,0x00,0x94,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x43,0x6f,0x6c,0x75,0x6d,0x6e,0x73,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x02,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x07,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x1f,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x1f,0x00,0x00,0x00,0x07,0x00,0x00,0x00,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x35,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x70,0x61,0x72,0x64,0x00,0x00,0x00,0x94,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x51,0x75,0x61,0x6c,0x69,0x74,0x79,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x08,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x0a,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x0a,0x00,0x00,0x00,0x08,0x00,0x00,0x00,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x34,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x70,0x61,0x72,0x64,0x00,0x00,0x00,0x94,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x01,0x06,0x00,0x28,0x00,0x00,0x00,0x0b,0x44,0x69,0x73,0x74,0x6f,0x72,0x74,0x69,0x6f,0x6e,0x20,0x4d,0x65,0x73,0x68,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x20,0x00,0x00,0x00,0x00,0xd2,0x04,0x00,0x00,0x30,0x6a,0xc3,0x30,0x50,0x98,0x1f,0x23,0xef,0xbe,0xad,0xde,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x61,0x52,0x62,0x70,0x00,0x00,0x00,0xb4,0x00,0x00,0x00,0x02,0x00,0x00,0x00,0x02,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x0d,0x0d,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x3e,0xaa,0xaa,0x9f,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x3e,0xaa,0xaa,0x9f,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0x80,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0x80,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0x80,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0x80,0x00,0x00,0x3e,0xaa,0xaa,0x9f,0x3f,0x2a,0xaa,0x9f,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0x80,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0x2a,0xaa,0x9f,0x3e,0xaa,0xaa,0x9f,0x3f,0x80,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0x80,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0x80,0x00,0x00,0x3f,0x80,0x00,0x00,0x3f,0x80,0x00,0x00,0x3f,0x80,0x00,0x00,0x3f,0x2a,0xaa,0x9f,0x3f,0x80,0x00,0x00,0x3f,0x80,0x00,0x00,0x3f,0x80,0x00,0x00,0x3f,0x80,0x00,0x00,0x3f,0x2a,0xaa,0x9f,0x3f,0x80,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x39,0xde,0x74,0x64,0x67,0x70,0x74,0x64,0x73,0x62,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x09,0x74,0x64,0x73,0x6e,0x00,0x00,0x00,0x0a,0x4d,0x65,0x73,0x68,0x20,0x57,0x61,0x72,0x70,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x30,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0xda,0x74,0x64,0x62,0x73,0x74,0x64,0x73,0x62,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x03,0x74,0x64,0x73,0x6e,0x00,0x00,0x00,0x01,0x00,0x00,0x74,0x64,0x62,0x34,0x00,0x00,0x00,0x7c,0xdb,0x99,0x00,0x01,0x00,0x01,0x00,0x00,0x00,0x01,0x00,0x00,0x00,0x00,0x64,0x00,0x3f,0x1a,0x36,0xe2,0xeb,0x1c,0x43,0x2d,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x04,0x04,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x30,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x63,0x64,0x61,0x74,0x00,0x00,0x00,0x28,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x70,0x69,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x0d,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x31,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0xf2,0x74,0x64,0x62,0x73,0x74,0x64,0x73,0x62,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x01,0x74,0x64,0x73,0x6e,0x00,0x00,0x00,0x05,0x52,0x6f,0x77,0x73,0x00,0x00,0x74,0x64,0x62,0x34,0x00,0x00,0x00,0x7c,0xdb,0x99,0x00,0x01,0x00,0x01,0x00,0x00,0xff,0xff,0xff,0xff,0x00,0x00,0x64,0x00,0x3f,0x1a,0x36,0xe2,0xeb,0x1c,0x43,0x2d,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x04,0x04,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x63,0x64,0x61,0x74,0x00,0x00,0x00,0x28,0x40,0x1c,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x75,0x6d,0x00,0x00,0x00,0x08,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x75,0x4d,0x00,0x00,0x00,0x08,0x40,0x3f,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x32,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0xf4,0x74,0x64,0x62,0x73,0x74,0x64,0x73,0x62,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x01,0x74,0x64,0x73,0x6e,0x00,0x00,0x00,0x08,0x43,0x6f,0x6c,0x75,0x6d,0x6e,0x73,0x00,0x74,0x64,0x62,0x34,0x00,0x00,0x00,0x7c,0xdb,0x99,0x00,0x01,0x00,0x01,0x00,0x00,0xff,0xff,0xff,0xff,0x00,0x00,0x64,0x00,0x3f,0x1a,0x36,0xe2,0xeb,0x1c,0x43,0x2d,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x04,0x04,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x63,0x64,0x61,0x74,0x00,0x00,0x00,0x28,0x40,0x1c,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x75,0x6d,0x00,0x00,0x00,0x08,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x75,0x4d,0x00,0x00,0x00,0x08,0x40,0x3f,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x35,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x00,0xf4,0x74,0x64,0x62,0x73,0x74,0x64,0x73,0x62,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x01,0x74,0x64,0x73,0x6e,0x00,0x00,0x00,0x08,0x51,0x75,0x61,0x6c,0x69,0x74,0x79,0x00,0x74,0x64,0x62,0x34,0x00,0x00,0x00,0x7c,0xdb,0x99,0x00,0x01,0x00,0x01,0x00,0x00,0xff,0xff,0xff,0xff,0x00,0x00,0x64,0x00,0x3f,0x1a,0x36,0xe2,0xeb,0x1c,0x43,0x2d,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x04,0x04,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x63,0x64,0x61,0x74,0x00,0x00,0x00,0x28,0x40,0x20,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x75,0x6d,0x00,0x00,0x00,0x08,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x75,0x4d,0x00,0x00,0x00,0x08,0x40,0x24,0x00,0x00,0x00,0x00,0x00,0x00,0x74,0x64,0x6d,0x6e,0x00,0x00,0x00,0x28,0x41,0x44,0x42,0x45,0x20,0x4d,0x45,0x53,0x48,0x20,0x57,0x41,0x52,0x50,0x2d,0x30,0x30,0x30,0x34,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x4c,0x49,0x53,0x54,0x00,0x00,0x02,0x28,0x74,0x64,0x62,0x73,0x74,0x64,0x73,0x62,0x00,0x00,0x00,0x04,0x00,0x00,0x00,0x01,0x74,0x64,0x73,0x6e,0x00,0x00,0x00,0x10,0x44,0x69,0x73,0x74,0x6f,0x72,0x74,0x69,0x6f,0x6e,0x20,0x4d,0x65,0x73,0x68,0x00,0x74,0x64,0x62,0x34,0x00,0x00,0x00,0x7c,0xdb,0x99,0x00,0x01,0x00,0x06,0x00,0x01,0x00,0x06,0x00,0x07,0x00,0x00,0x64,0x00,0x3f,0x1a,0x36,0xe2,0xeb,0x1c,0x43,0x2d,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x3f,0xf0,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x00,0x04,0x01,0x00,0x00,0x00,0xa4,0x96,0x68,0x01,0x01,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00])

    @staticmethod
    def _write_mesh_warp_ffx(filename, grid_res_x, grid_res_y, grid,
                             fps, frame_offset):
        """Write a single .ffx mesh warp preset file.

        Tangent handles are derived from neighboring grid points
        (central differences) rather than a separate Jacobian, matching
        the 3DE4 approach but without needing an analytical Jacobian.

        Args:
            filename: Output .ffx path.
            grid_res_x/y: Grid resolution (e.g. 11).
            grid: 2D list from _build_stmap_grid().  Each entry is
                [src_x, src_y, dst_x, dst_y, sample_x, sample_y].
            fps: Scene frame rate.
            frame_offset: Maya start frame number, used for AE timecode.
        """
        frames = 1  # Static distortion  -- single keyframe

        # Build mesh point data (aRbs container with one aRbp sub-chunk)
        aRbs_chunk = bytearray(b'aRbs')

        # Single frame  -- one aRbp header
        rows = grid_res_y + 1
        cols = grid_res_x + 1
        s = rows * cols * 4 * 10 + 12 + 8
        aRbp = bytearray(b'aRbp')
        aRbp += struct.pack(">I", s)
        aRbp += struct.pack(">I", rows)
        aRbp += struct.pack(">I", cols)
        aRbp += bytearray([0x00, 0x00, 0x00, 0x00,
                           0x00, 0x00, 0x00, 0x00,
                           0x00, 0x00, 0x0D, 0x0D])
        aRbs_chunk += aRbp

        # Iterate grid top-to-bottom (y=0 is top, matching AE space)
        for y in range(rows):
            for x in range(cols):
                # Anchor point with Y-flip for AE coordinate system
                pointx = grid[y][x][2]
                pointy = 1.0 - grid[y][x][3]

                # Tangent handles  -- geometric 1/3-neighbour method.
                #
                # Each handle points directly at the neighbouring
                # anchor, 1/3 of the way there.  At grid boundaries
                # the missing neighbour is mirrored from the opposite
                # side so handles stay symmetric.  This matches the
                # 3DE4 reference exporter and cannot overshoot.

                # Helper: neighbour anchor in AE space
                def _nbr(ny, nx):
                    return (grid[ny][nx][2],
                            1.0 - grid[ny][nx][3])

                # X-direction (right / left)
                if x < grid_res_x:
                    rx, ry = _nbr(y, x + 1)
                    r_off = ((rx - pointx) / 3.0,
                             (ry - pointy) / 3.0)
                else:
                    r_off = None
                if x > 0:
                    lx, ly = _nbr(y, x - 1)
                    l_off = ((lx - pointx) / 3.0,
                             (ly - pointy) / 3.0)
                else:
                    l_off = None
                # Fill missing boundary from opposite side (mirrored)
                if r_off is None:
                    r_off = (-l_off[0], -l_off[1])
                if l_off is None:
                    l_off = (-r_off[0], -r_off[1])

                # Y-direction (top / bottom)
                if y > 0:
                    tx, ty = _nbr(y - 1, x)
                    t_off = ((tx - pointx) / 3.0,
                             (ty - pointy) / 3.0)
                else:
                    t_off = None
                if y < grid_res_y:
                    bx, by = _nbr(y + 1, x)
                    b_off = ((bx - pointx) / 3.0,
                             (by - pointy) / 3.0)
                else:
                    b_off = None
                if t_off is None:
                    t_off = (-b_off[0], -b_off[1])
                if b_off is None:
                    b_off = (-t_off[0], -t_off[1])

                ta_rx = pointx + r_off[0]
                ta_ry = pointy + r_off[1]
                ta_lx = pointx + l_off[0]
                ta_ly = pointy + l_off[1]
                ta_ox = pointx + t_off[0]
                ta_oy = pointy + t_off[1]
                ta_ux = pointx + b_off[0]
                ta_uy = pointy + b_off[1]

                # Write 5 float pairs: anchor, top, right, bottom, left
                aRbs_chunk += struct.pack(">ff", pointx, pointy)
                aRbs_chunk += struct.pack(">ff", ta_ox, ta_oy)
                aRbs_chunk += struct.pack(">ff", ta_rx, ta_ry)
                aRbs_chunk += struct.pack(">ff", ta_ux, ta_uy)
                aRbs_chunk += struct.pack(">ff", ta_lx, ta_ly)

        # Build timing chunks (single keyframe)
        list_chunk = bytearray([
            0x6C, 0x69, 0x73, 0x74, 0x6C, 0x68, 0x64, 0x33,
            0x00, 0x00, 0x00, 0x34, 0x00, 0xD0, 0x0B, 0xEE,
            0x33, 0x04, 0x1D, 0x18, 0x00, 0x00, 0x00, 0x03,
            0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x3C,
            0x00, 0x00, 0x00, 0x04, 0x00, 0x00, 0x00, 0x01,
            0x00, 0x00, 0x00, 0x04, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x94, 0xE7, 0xEC, 0x01,
            0xD4, 0xE8, 0xEC, 0x01, 0x0C, 0xAF, 0xEB, 0x01,
        ])
        list_chunk[20:24] = struct.pack(">I", frames)

        # ldat chunk  -- one 60-byte keyframe record
        fps_factor = 100.0 / fps
        ldat = bytearray(b'ldat')
        ldat += struct.pack(">I", frames * 60)
        timecode = int(frame_offset * fps_factor) << 8
        ldat += struct.pack(">I", timecode)
        ldat += struct.pack(">I", 0x01010001)
        ldat += struct.pack(">I", 2)
        ldat += struct.pack(">I", 0)
        ldat += struct.pack(">d", 0.0)
        ldat += struct.pack(">d", 1.0)
        ldat += struct.pack(">d", 1.0)
        ldat += struct.pack(">d", 1.0)
        ldat += struct.pack(">d", 1.0)
        ldat += struct.pack(">f", 0.0)

        # Assemble LIST chunks
        def _make_list(chunks):
            data = bytearray(b'LIST')
            total = sum(len(c) for c in chunks)
            data += struct.pack(">I", total)
            for c in chunks:
                data += c
            return data

        LIST_timing = _make_list([list_chunk, ldat])
        LIST_mesh = _make_list([aRbs_chunk])
        end_chunk = bytearray([
            0x74, 0x64, 0x6D, 0x6E, 0x00, 0x00, 0x00, 0x28,
            0x41, 0x44, 0x42, 0x45, 0x20, 0x47, 0x72, 0x6F,
            0x75, 0x70, 0x20, 0x45, 0x6E, 0x64, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        ])

        # Get main skeleton and patch it
        a = Exporter._ffx_main_chunks()
        a += LIST_timing
        a += LIST_mesh
        a += end_chunk

        lt = len(LIST_timing)
        lm = len(LIST_mesh) + len(end_chunk)
        a[4:8] = struct.pack(">I", 3152 + lt + lm)
        a[40:44] = struct.pack(">I", 3116 + lt + lm)
        a[422:426] = struct.pack(">I", 2734 + lt + lm)
        a[1722:1726] = struct.pack(">I", 1434 + lt + lm)
        a[2984:2988] = struct.pack(">I", 172 + lt)
        a[826:830] = struct.pack(">I", grid_res_x)
        a[1030:1034] = struct.pack(">I", grid_res_y)

        # AE Mesh Warp only supports these grid sizes (matches effect UI dropdown)
        lup = {7: 28, 11: 38, 13: 42, 19: 51}
        for axis, val in [("X", grid_res_x), ("Y", grid_res_y)]:
            if val not in lup:
                raise ValueError(
                    "Mesh Warp grid resolution {} ({}) is not supported by "
                    "After Effects. Valid values: {}".format(
                        axis, val, sorted(lup)))
        a[2261] = lup[grid_res_x]
        a[2561] = lup[grid_res_y]

        v1, v2 = Exporter._ae_fib(frames)
        a[3192:3196] = struct.pack(">I", int(v1))
        a[3208:3212] = struct.pack(">I", int(v2))

        with open(filename, "wb") as f:
            f.write(a)

    # --- JSX Mesh Warp Adjustment Layer ---

    @staticmethod
    def _jsx_mesh_warp_adjustment(ffx_filename, label, duration):
        """Generate JSX lines to create an adjustment layer with a mesh
        warp preset applied.  The layer is placed at the top of the comp.

        Args:
            ffx_filename: Basename of the .ffx file (resolved relative
                to the JSX script's directory).
            label: Display name for the adjustment layer.
            duration: Comp duration in seconds.
        """
        jsx = []
        safe_var = re.sub(r'[^A-Za-z0-9_]', '_', label)
        jsx_ffx = Exporter._escape_jsx_string(
            ffx_filename.replace("\\", "/"))

        jsx.append("// Mesh Warp: {}".format(label))
        jsx.append("var _scriptDir_{v} = (new File($.fileName)).parent;".format(
            v=safe_var))
        jsx.append(
            "var ffxFile_{v} = new File("
            "_scriptDir_{v}.fsName + '/' + '{f}');".format(
                v=safe_var, f=jsx_ffx))
        jsx.append(
            "if (!ffxFile_{v}.exists) ffxFile_{v} = File.openDialog("
            "'Locate {f}', '*.ffx', false);".format(v=safe_var, f=jsx_ffx))
        jsx.append(
            "if (ffxFile_{v}) {{".format(v=safe_var))
        jsx.append(
            "    var adj_{v} = comp.layers.addSolid("
            "[0,0,0], '{lbl}', comp.width, comp.height, 1.0, {dur});".format(
                v=safe_var, lbl=Exporter._escape_jsx_string(label),
                dur=duration))
        jsx.append(
            "    adj_{v}.adjustmentLayer = true;".format(v=safe_var))
        jsx.append(
            "    adj_{v}.moveToBeginning();".format(v=safe_var))
        jsx.append(
            "    adj_{v}.applyPreset(ffxFile_{v});".format(v=safe_var))
        # Rename the Mesh Warp effect so it reads as
        # "undistort" / "distort" in the Effect Controls panel.
        # (label is "Lens Undistort" / "Lens Redistort".)
        effect_name = ("undistort" if label.endswith("Undistort")
                       else "distort")
        jsx.append(
            "    for (var i_{v} = adj_{v}.Effects.numProperties; "
            "i_{v} >= 1; i_{v}--) {{".format(v=safe_var))
        jsx.append(
            "        var ef_{v} = adj_{v}.Effects.property(i_{v});".format(
                v=safe_var))
        jsx.append(
            "        if (ef_{v}.matchName == 'ADBE Mesh Warp') "
            "{{ ef_{v}.name = '{n}'; break; }}".format(
                v=safe_var, n=effect_name))
        jsx.append("    }")
        jsx.append(
            "    adj_{v}.enabled = false;".format(v=safe_var))
        jsx.append("}")
        jsx.append("")
        return jsx

    # --- Mesh Warp Orchestrator ---

    def _export_mesh_warp_presets(self, ae_dir, scene_base, version_str,
                                  stmap_undistort, stmap_redistort,
                                  fps, start_frame, duration):
        """Read STMaps, write .ffx presets, return JSX lines.

        Called from export_jsx() when STMap paths are provided.
        Returns a list of JSX lines to insert before the footer.

        AE Mesh Warp is a forward warp (image follows mesh vertices
        from rest positions to anchor positions), while STMaps define
        an inverse warp (each pixel says "sample FROM here").  To
        convert correctly we must use the OPPOSITE STMap for each
        direction:
          - Undistort mesh warp ← redistort STMap
          - Redistort mesh warp ← undistort STMap
        """
        grid_res = 11
        jsx_lines = []

        # STMaps are crossed: forward-warp anchor positions require
        # the inverse map for the opposite direction.
        for label, stmap_path in [
            ("Undistort", stmap_redistort),
            ("Redistort", stmap_undistort),
        ]:
            if not stmap_path:
                continue
            self._trace("Reading STMap: {}".format(
                os.path.basename(stmap_path)))
            img_w, img_h, pixels = Exporter._read_stmap_pixels(stmap_path)

            # Detect overscan  -- STMap edge values extending beyond
            # [0,1] indicate the warp covers a larger area than the
            # frame.  Sample all four edges to find the true extent.
            overscan_x = 0.0
            overscan_y = 0.0
            edge_samples = grid_res + 1
            min_u = float('inf')
            max_u = float('-inf')
            min_v = float('inf')
            max_v = float('-inf')
            for i in range(edge_samples):
                t = i / float(edge_samples - 1)
                for sx, sy in [(0.0, t), (1.0, t),
                               (t, 0.0), (t, 1.0)]:
                    u, v = Exporter._sample_stmap(
                        pixels, img_w, img_h, sx, sy)
                    min_u = min(min_u, u)
                    max_u = max(max_u, u)
                    min_v = min(min_v, v)
                    max_v = max(max_v, v)
            overscan_x = max(0.0, -min(min_u, 0.0),
                             max(max_u - 1.0, 0.0))
            overscan_y = max(0.0, -min(min_v, 0.0),
                             max(max_v - 1.0, 0.0))

            grid = Exporter._build_stmap_grid(
                pixels, img_w, img_h, grid_res,
                overscan_x, overscan_y)

            # Diagnostic: log STMap properties and key grid positions
            self._trace("{} STMap: {}x{}, overscan=({:.4f}, {:.4f}), "
                     "UV range U=[{:.4f},{:.4f}] V=[{:.4f},{:.4f}]".format(
                         label, img_w, img_h,
                         overscan_x, overscan_y,
                         min_u, max_u, min_v, max_v))
            _gr = grid_res
            for _gy, _gx, _lbl in [
                (0, 0, "top-left"), (0, _gr, "top-right"),
                (_gr, 0, "bot-left"), (_gr, _gr, "bot-right"),
                (_gr // 2, _gr // 2, "center"),
            ]:
                _e = grid[_gy][_gx]
                self._trace("  grid[{},{}] ({}) src=({:.4f},{:.4f}) "
                         "dst=({:.4f},{:.4f}) -> AE=({:.4f},{:.4f})".format(
                             _gy, _gx, _lbl,
                             _e[0], _e[1], _e[2], _e[3],
                             _e[2], 1.0 - _e[3]))

            tag = "remove_LD" if label == "Undistort" else "apply_LD"
            ffx_name = "{}_mesh_warp_{}_{}.ffx".format(
                scene_base, tag, version_str)
            ffx_path = os.path.join(ae_dir, ffx_name)

            self._trace("Writing .ffx preset: {}".format(ffx_name))
            Exporter._write_mesh_warp_ffx(
                ffx_path, grid_res, grid_res, grid,
                fps, int(start_frame))

            jsx_lines.extend(Exporter._jsx_mesh_warp_adjustment(
                ffx_name, "Lens {}".format(label), duration))

        return jsx_lines

    # --- JSX Source Footage ---

    @staticmethod
    def _jsx_footage(image_path, fps, duration, comp_width, comp_height):
        """Generate JSX lines to import source footage as background layer.

        The footage is imported as a sequence and added to the comp.
        If the file doesn't exist on the AE machine, a placeholder is
        created instead.  The layer is moved to the bottom of the stack.

        image_path may be relative (to the JSX file) or absolute (if on
        a different drive).  Relative paths are resolved against the
        running script's parent folder via ``$.fileName``.
        """
        jsx = []
        # Normalize path separators for JSX (forward slashes)
        jsx_path = Exporter._escape_jsx_string(
            image_path.replace("\\", "/"))

        jsx.append("// Source footage")
        # Resolve relative paths against the JSX file's directory
        if not os.path.isabs(image_path):
            jsx.append("var _scriptDir = (new File($.fileName)).parent;")
            jsx.append(
                "var footageFile = new File("
                "_scriptDir.fsName + '/' + '{}');".format(jsx_path))
        else:
            jsx.append("var footageFile = File('{}');".format(jsx_path))
        jsx.append("var srcFootage;")
        jsx.append("if (!footageFile.exists) {")
        jsx.append("    srcFootage = app.project.importPlaceholder("
                   "'SourcePH', {w}, {h}, {fps}, {dur});".format(
                       w=comp_width, h=comp_height, fps=fps, dur=duration))
        jsx.append("} else {")
        jsx.append("    var footageOpts = new ImportOptions();")
        jsx.append("    footageOpts.file = footageFile;")
        jsx.append("    footageOpts.sequence = true;")
        jsx.append("    footageOpts.importAs = ImportAsType.FOOTAGE;")
        jsx.append("    srcFootage = app.project.importFile(footageOpts);")
        jsx.append("};")
        jsx.append("srcFootage.pixelAspect = 1;")
        jsx.append("srcFootage.mainSource.conformFrameRate = {};".format(fps))
        jsx.append(
            "if (srcFootage.mainSource.hasAlpha) "
            "srcFootage.mainSource.alphaMode = AlphaMode.IGNORE;")
        jsx.append("srcFootage.parentFolder = platesFolder;")
        jsx.append("var bkgLayer = comp.layers.add(srcFootage, {});".format(
            duration))
        jsx.append("srcFootage.selected = false;")
        jsx.append("bkgLayer.startTime = 0;")
        jsx.append("bkgLayer.moveToEnd();")
        jsx.append("bkgLayer.guideLayer = true;")
        jsx.append("")
        return jsx

    # --- JSX Solid from Plane ---

    def _jsx_solid_from_plane(self, geo_child, start_frame, end_frame,
                              fps, comp_width, comp_height, ae_scale):
        """Generate JSX that creates an AE solid to represent a Maya plane.

        A simple quad in Maya becomes a 3-D solid in AE (matching the
        SynthEyes direct-export behavior).  The solid is created at comp
        dimensions, then turned and scaled to lie exactly on the Maya
        plane: whichever two of its local axes it spans (a ground
        plane, a wall, a card), sized by its local extent times its
        world scale, centered on its world bounding box.  Read once at
        the current frame (the export pins it to the start frame).
        """
        jsx = []
        short_name = geo_child.rsplit("|", 1)[-1]
        layer_var = "solid_{}".format(self._sanitize_jsx_var(short_name))
        layer_name = self._escape_jsx_string(short_name)
        comp_cx = comp_width / 2.0
        comp_cy = comp_height / 2.0

        # The plane spans its two largest local extents (axes i, j).
        # Shape bounding box size is object space, in UI units.
        shape = (cmds.listRelatives(
            geo_child, shapes=True, type="mesh", fullPath=True) or [None])[0]
        local_size = list(cmds.getAttr(shape + ".boundingBoxSize")[0])
        ax_i, ax_j = sorted(sorted(
            range(3), key=lambda a: local_size[a])[1:])
        _, _, ws = self._world_matrix_to_ae(
            geo_child, ae_scale, comp_cx, comp_cy)

        # Solid scale: map comp-sized solid to Maya-plane AE dimensions
        ae_w = local_size[ax_i] * ws[ax_i] * ae_scale
        ae_d = local_size[ax_j] * ws[ax_j] * ae_scale
        scale_x = ae_w / comp_width * 100.0
        scale_y = ae_d / comp_height * 100.0
        scale_z = 100.0

        if cmds.listConnections(
                ["{}.{}".format(geo_child, a) for a in (
                    "tx", "ty", "tz", "rx", "ry", "rz",
                    "sx", "sy", "sz")],
                source=True, destination=False):
            self.log("JSX: plane '{}' is animated; its AE solid holds "
                     "the start frame.".format(short_name))

        jsx.append(
            "var {v} = comp.layers.addSolid("
            "[0.5, 0.5, 0.5], '{nm}', {w}, {h}, 1.0, comp.duration);".format(
                v=layer_var, nm=layer_name, w=comp_width, h=comp_height))
        jsx.append("{v}.threeDLayer = true;".format(v=layer_var))
        jsx.append("{v}.shy = true;".format(v=layer_var))
        jsx.append("")

        # Orientation: the solid's X runs along the plane's axis i, its
        # Y along axis j and its Z along the normal. As a Maya frame
        # (rows = where each solid axis points in world), that is
        # (R e_i, -R e_j, -R (e_i x e_j)) with R the plane's world
        # rotation -- for a ground plane, the old fixed rx=-90.
        m = cmds.xform(geo_child, query=True, worldSpace=True,
                       matrix=True)
        axes = []
        for a in range(3):
            row = m[4 * a:4 * a + 3]
            length = math.sqrt(sum(c * c for c in row)) or 1.0
            axes.append([c / length for c in row])
        ui, uj = axes[ax_i], axes[ax_j]
        normal = [ui[1] * uj[2] - ui[2] * uj[1],
                  ui[2] * uj[0] - ui[0] * uj[2],
                  ui[0] * uj[1] - ui[1] * uj[0]]
        rot = self._ae_euler_from_rows(
            [ui, [-c for c in uj], [-c for c in normal]])

        # Position: the center of the quad (its world bounding box
        # center), which need not be its pivot.
        bbox = cmds.exactWorldBoundingBox(geo_child)
        center = [(bbox[a] + bbox[a + 3]) * 0.5 for a in range(3)]
        pos = (center[0] * ae_scale + comp_cx,
               -center[1] * ae_scale + comp_cy,
               -center[2] * ae_scale)

        jsx.append("{v}.position.setValue([{x:.10f}, {y:.10f}, {z:.10f}]);".format(
            v=layer_var, x=pos[0], y=pos[1], z=pos[2]))
        jsx.append("{v}.rotationX.setValue({:.10f});".format(rot[0], v=layer_var))
        jsx.append("{v}.rotationY.setValue({:.10f});".format(rot[1], v=layer_var))
        jsx.append("{v}.rotationZ.setValue({:.10f});".format(rot[2], v=layer_var))
        jsx.append("{v}.scale.setValue([{:.10f}, {:.10f}, {:.10f}]);".format(
            scale_x, scale_y, scale_z, v=layer_var))
        jsx.append("")
        return jsx

    # --- JSX Mesh from Geo (OBJ Import) ---

    def _jsx_mesh_from_geo(self, geo_child, obj_filename, start_frame,
                           end_frame, fps, comp_width, comp_height, ae_scale):
        """Generate JSX lines that import an OBJ file into the AE comp.

        Uses ImportOptions + importFile() + layers.add() so the actual
        3-D geometry is visible in After Effects, rather than a bare null.
        """
        jsx = []
        short_name = geo_child.rsplit("|", 1)[-1]
        layer_var = "mesh_{}".format(self._sanitize_jsx_var(short_name))
        footage_var = "objFootage_{}".format(
            self._sanitize_jsx_var(short_name))
        layer_name = self._escape_jsx_string(short_name)
        obj_fn_escaped = self._escape_jsx_string(obj_filename)

        comp_cx = comp_width / 2.0
        comp_cy = comp_height / 2.0

        # AE maps 1 OBJ unit = 512 pixels at 100 % scale.
        scale_factor = ae_scale * 100.0 / 512.0

        # Import the OBJ file from the same directory as the JSX script.
        jsx.append("var importOptions = new ImportOptions();")
        jsx.append(
            "importOptions.file = File("
            "new File($.fileName).parent.fsName + '/{fn}');".format(
                fn=obj_fn_escaped))
        jsx.append(
            "var {fv} = app.project.importFile(importOptions);".format(
                fv=footage_var))
        jsx.append("{fv}.selected = false;".format(fv=footage_var))
        jsx.append(
            "if (typeof geoFolder !== 'undefined') "
            "{fv}.parentFolder = geoFolder;".format(fv=footage_var))
        jsx.append("app.beginSuppressDialogs();")
        jsx.append(
            "var {lv} = comp.layers.add({fv}, comp.duration);".format(
                lv=layer_var, fv=footage_var))
        jsx.append("{lv}.name = '{nm}';".format(
            lv=layer_var, nm=layer_name))
        jsx.append("{lv}.shy = true;".format(lv=layer_var))
        jsx.append("app.endSuppressDialogs(true);")
        jsx.append("")

        # Check for any animation source: direct animCurves,
        # constraints, or other driven connections on TRS.
        is_animated = bool(
            cmds.listConnections(geo_child, type="animCurve"))
        if not is_animated:
            for attr in ("tx", "ty", "tz", "rx", "ry", "rz",
                         "sx", "sy", "sz"):
                conns = cmds.listConnections(
                    "{}.{}".format(geo_child, attr),
                    source=True, destination=False) or []
                if conns:
                    is_animated = True
                    break

        if is_animated:
            jsx.append("var timesArray = new Array();")
            jsx.append("var posArray = new Array();")
            jsx.append("var rotXArray = new Array();")
            jsx.append("var rotYArray = new Array();")
            jsx.append("var rotZArray = new Array();")
            jsx.append("var scaleArray = new Array();")

            rot = None
            for frame in range(int(start_frame), int(end_frame) + 1):
                pos, frame_rot, ws = self._world_matrix_to_ae(
                    geo_child, ae_scale, comp_cx, comp_cy, time=frame
                )
                rot = self._continuous_euler(rot, frame_rot)
                sx = ws[0] * scale_factor
                sy = ws[1] * scale_factor
                sz = ws[2] * scale_factor

                time_sec = (frame - start_frame) / fps

                jsx.append("timesArray.push({:.10f});".format(time_sec))
                jsx.append("posArray.push([{:.10f}, {:.10f}, {:.10f}]);".format(
                    pos[0], pos[1], pos[2]))
                jsx.append("rotXArray.push({:.10f});".format(rot[0]))
                jsx.append("rotYArray.push({:.10f});".format(rot[1]))
                jsx.append("rotZArray.push({:.10f});".format(rot[2]))
                jsx.append("scaleArray.push([{:.10f}, {:.10f}, {:.10f}]);".format(
                    sx, sy, sz))

            jsx.append("")
            jsx.append("{v}.position.setValuesAtTimes(timesArray, posArray);".format(v=layer_var))
            jsx.append("{v}.rotationX.setValuesAtTimes(timesArray, rotXArray);".format(v=layer_var))
            jsx.append("{v}.rotationY.setValuesAtTimes(timesArray, rotYArray);".format(v=layer_var))
            jsx.append("{v}.rotationZ.setValuesAtTimes(timesArray, rotZArray);".format(v=layer_var))
            jsx.append("{v}.scale.setValuesAtTimes(timesArray, scaleArray);".format(v=layer_var))
        else:
            pos, rot, ws = self._world_matrix_to_ae(
                geo_child, ae_scale, comp_cx, comp_cy
            )
            sx = ws[0] * scale_factor
            sy = ws[1] * scale_factor
            sz = ws[2] * scale_factor

            jsx.append("{v}.position.setValue([{:.10f}, {:.10f}, {:.10f}]);".format(
                pos[0], pos[1], pos[2], v=layer_var))
            jsx.append("{v}.rotationX.setValue({:.10f});".format(rot[0], v=layer_var))
            jsx.append("{v}.rotationY.setValue({:.10f});".format(rot[1], v=layer_var))
            jsx.append("{v}.rotationZ.setValue({:.10f});".format(rot[2], v=layer_var))
            jsx.append("{v}.scale.setValue([{:.10f}, {:.10f}, {:.10f}]);".format(
                sx, sy, sz, v=layer_var))

        jsx.append("")
        return jsx

    def _jsx_null_from_locator(self, locator_node, start_frame, end_frame,
                               fps, comp_width, comp_height, ae_scale):
        """Generate JSX for a Maya locator as a position-only 3D null in AE.

        Used for SynthEyes tracking markers  -- no OBJ, no rotation/scale.
        """
        jsx = []
        short_name = locator_node.rsplit("|", 1)[-1]
        layer_var = "loc_{}".format(self._sanitize_jsx_var(short_name))
        layer_name = self._escape_jsx_string(short_name)
        comp_cx = comp_width / 2.0
        comp_cy = comp_height / 2.0

        jsx.append("var {var} = comp.layers.addNull();".format(var=layer_var))
        jsx.append("{var}.name = '{name}';".format(
            var=layer_var, name=layer_name))
        jsx.append("{var}.threeDLayer = true;".format(var=layer_var))
        jsx.append("{var}.shy = true;".format(var=layer_var))
        jsx.append(
            "{var}.property('Anchor Point')"
            ".setValue([0, 0, 0]);".format(var=layer_var)
        )
        jsx.append("")

        is_animated = bool(
            cmds.listConnections(locator_node, type="animCurve"))
        if not is_animated:
            for attr in ("tx", "ty", "tz", "rx", "ry", "rz",
                         "sx", "sy", "sz"):
                conns = cmds.listConnections(
                    "{}.{}".format(locator_node, attr),
                    source=True, destination=False) or []
                if conns:
                    is_animated = True
                    break

        if is_animated:
            jsx.append("var timesArray = new Array();")
            jsx.append("var posArray = new Array();")

            for frame in range(int(start_frame), int(end_frame) + 1):
                pos, _, _ = self._world_matrix_to_ae(
                    locator_node, ae_scale, comp_cx, comp_cy,
                    time=frame
                )
                time_sec = (frame - start_frame) / fps

                jsx.append("timesArray.push({:.10f});".format(time_sec))
                jsx.append(
                    "posArray.push([{:.10f}, {:.10f}, {:.10f}]);".format(
                        pos[0], pos[1], pos[2]
                    )
                )

            jsx.append("")
            jsx.append(
                "{v}.position"
                ".setValuesAtTimes(timesArray, posArray);".format(
                    v=layer_var)
            )
        else:
            pos, _, _ = self._world_matrix_to_ae(
                locator_node, ae_scale, comp_cx, comp_cy
            )
            jsx.append(
                "{v}.position"
                ".setValue([{x:.10f}, {y:.10f}, {z:.10f}]);".format(
                    v=layer_var, x=pos[0], y=pos[1], z=pos[2])
            )
        jsx.append("")
        return jsx

    # --- JSX Orchestrator ---

    def export_jsx(self, jsx_path, obj_paths, camera, geo_children,
                   start_frame, end_frame,
                   stmap_undistort="", stmap_redistort="",
                   raw_plate=""):
        """Export After Effects JSX + OBJ files.

        Args:
            jsx_path: Output .jsx file path.
            obj_paths: dict of {geo_child_name: obj_file_path}.
            camera: Maya camera transform (or None).
            geo_children: list of pre-filtered geo child transforms.
            start_frame: First frame.
            end_frame: Last frame.
            stmap_undistort: Path to undistort STMap EXR (optional).
            stmap_redistort: Path to redistort STMap EXR (optional).
            raw_plate: Path to raw (distorted) plate first frame (optional).

        Returns:
            bool: True on success.
        """
        try:
            fps = self._get_fps()
            # Use actual plate resolution for the AE comp size rather
            # than Maya's render settings (which may not match the
            # source footage).
            comp_width, comp_height = self._get_image_plane_resolution(
                camera)
            duration = (end_frame - start_frame + 1) / fps
            ae_scale = self._compute_ae_scale(camera) if camera else 1.0

            scene_short = cmds.file(
                query=True, sceneName=True, shortName=True
            )
            scene_base = VersionParser.get_scene_base_name(scene_short)

            jsx_lines = []

            # Header
            jsx_lines.extend(self._jsx_header(scene_base))

            # Helpers
            jsx_lines.extend(self._jsx_helpers())

            # Main function
            jsx_lines.append("function SceneImportFunction() {")
            jsx_lines.append("")
            jsx_lines.append("app.exitAfterLaunchAndEval = false;")
            jsx_lines.append("")
            jsx_lines.append("app.beginUndoGroup('Scene Import');")
            jsx_lines.append("")

            # Create composition and file it into a _Comps folder
            jsx_lines.append(
                "var compsFolder = app.project.items.addFolder('_Comps');")
            work_comp_name = scene_base + "_work"
            jsx_lines.append(
                "var comp = app.project.items.addComp('{name}', {w}, {h}, 1.0, {dur}, {fps});".format(
                    name=self._escape_jsx_string(work_comp_name),
                    w=comp_width, h=comp_height,
                    dur=duration, fps=fps
                )
            )
            jsx_lines.append("comp.parentFolder = compsFolder;")
            jsx_lines.append("comp.displayStartFrame = {};".format(
                int(start_frame)))
            jsx_lines.append("")

            # Animated layers are sampled with timed getAttr (no
            # timeline scrub), but static geo below is read at the
            # current time -- pin it to start_frame so results do not
            # depend on where the user's timeline happens to sit.
            cmds.currentTime(int(start_frame), edit=True)

            # Camera
            if camera:
                cam_jsx = self._jsx_camera(
                    camera, start_frame, end_frame, fps,
                    comp_width, comp_height, ae_scale
                )
                jsx_lines.extend(cam_jsx)

            # Create a project folder for geo assets
            if geo_children:
                jsx_lines.append(
                    "var geoFolder = app.project.items.addFolder('Geo');")
                jsx_lines.append("")

            # Export OBJs and generate null layers
            if geo_children:
                for child in geo_children:
                    # Use short name for display/keys, long path
                    # for Maya commands to avoid ambiguity
                    child_short = child.rsplit("|", 1)[-1]
                    child_lower = child_short.lower()

                    # Skip chisels groups entirely
                    if "chisels" in child_lower:
                        continue

                    # Nulls groups: each locator becomes a position-only null
                    if "nulls" in child_lower:
                        locator_transforms = cmds.listRelatives(
                            child, children=True, type="transform",
                            fullPath=True
                        ) or []
                        for loc_tfm in locator_transforms:
                            shapes = (
                                cmds.listRelatives(
                                    loc_tfm, shapes=True, type="locator"
                                ) or []
                            )
                            if not shapes:
                                continue
                            loc_jsx = self._jsx_null_from_locator(
                                loc_tfm, start_frame, end_frame,
                                fps, comp_width, comp_height, ae_scale
                            )
                            jsx_lines.extend(loc_jsx)
                        continue

                    # Individual locator → AE 3D null
                    loc_shapes = cmds.listRelatives(
                        child, shapes=True, type="locator") or []
                    if loc_shapes:
                        loc_jsx = self._jsx_null_from_locator(
                            child, start_frame, end_frame,
                            fps, comp_width, comp_height, ae_scale
                        )
                        jsx_lines.extend(loc_jsx)
                        continue

                    # Simple planes → AE solid (no OBJ needed)
                    if self._is_simple_plane(child):
                        geo_jsx = self._jsx_solid_from_plane(
                            child, start_frame, end_frame,
                            fps, comp_width, comp_height, ae_scale
                        )
                        jsx_lines.extend(geo_jsx)
                        continue

                    # Regular geo: OBJ import (skip if no mesh)
                    if child not in obj_paths:
                        continue
                    meshes = cmds.listRelatives(
                        child, allDescendents=True,
                        type="mesh", fullPath=True) or []
                    if not meshes:
                        continue
                    obj_path = obj_paths[child]
                    obj_filename = os.path.basename(obj_path)

                    self.export_obj(obj_path, child)

                    geo_jsx = self._jsx_mesh_from_geo(
                        child, obj_filename, start_frame, end_frame,
                        fps, comp_width, comp_height, ae_scale
                    )
                    jsx_lines.extend(geo_jsx)

            # Plates folder for footage items
            jsx_lines.append(
                "var platesFolder = app.project.items"
                ".addFolder('Plates');")
            jsx_lines.append("")

            # Source footage (from camera image plane, added last = bottom layer)
            if camera:
                img_path = self._get_image_plane_path(camera)
                if img_path:
                    # Make path relative to JSX file location when possible
                    try:
                        jsx_dir = os.path.dirname(os.path.abspath(jsx_path))
                        rel_path = os.path.relpath(img_path, jsx_dir)
                        footage_path = rel_path
                    except ValueError:
                        # Different drives on Windows  -- keep absolute
                        footage_path = img_path
                    jsx_lines.extend(self._jsx_footage(
                        footage_path, fps, duration,
                        comp_width, comp_height))

            # Mesh Warp lens distortion presets (adjustment layers at top)
            has_lens_distortion = bool(
                stmap_undistort or stmap_redistort)
            if has_lens_distortion:
                ae_dir = os.path.dirname(os.path.abspath(jsx_path))
                # "<base>_afterEffects_v04" carries the version; the
                # prePro3d folder above it is unversioned.
                _, v_str = VersionParser.parse_folder_name(
                    os.path.basename(ae_dir))
                mw_jsx = self._export_mesh_warp_presets(
                    ae_dir, scene_base, v_str,
                    stmap_undistort, stmap_redistort,
                    fps, start_frame, duration)
                jsx_lines.extend(mw_jsx)

            # Outer comp  -- wraps the work comp with the raw
            # (distorted) plate at its native resolution.
            has_outer_comp = False
            if has_lens_distortion and raw_plate:
                raw_res = None
                resolved_raw = self._resolve_image_sequence_path(
                    raw_plate)
                if resolved_raw and os.path.isfile(resolved_raw):
                    raw_res = self._get_image_resolution(resolved_raw)
                if raw_res:
                    has_outer_comp = True
                    raw_w, raw_h = raw_res
                    outer_comp_name = scene_base + "_comp"

                    # Make raw plate path relative to JSX when
                    # possible (same logic as undistorted plate).
                    try:
                        jsx_dir = os.path.dirname(
                            os.path.abspath(jsx_path))
                        raw_plate_jsx = os.path.relpath(
                            raw_plate, jsx_dir)
                    except ValueError:
                        raw_plate_jsx = raw_plate
                    # Relative only if relpath worked (it can't across
                    # drives): test the path we write, not the input.
                    raw_plate_is_abs = os.path.isabs(raw_plate_jsx)
                    raw_plate_jsx = self._escape_jsx_string(
                        raw_plate_jsx.replace("\\", "/"))

                    jsx_lines.append("// Outer comp - raw plate "
                                     "resolution")
                    jsx_lines.append(
                        "var outerComp = app.project.items.addComp("
                        "'{name}', {w}, {h}, 1.0, {dur}, {fps});"
                        .format(name=self._escape_jsx_string(
                                    outer_comp_name),
                                w=raw_w, h=raw_h,
                                dur=duration, fps=fps))
                    jsx_lines.append(
                        "outerComp.parentFolder = compsFolder;")
                    jsx_lines.append(
                        "outerComp.displayStartFrame = {};".format(
                            int(start_frame)))
                    jsx_lines.append("")

                    # Import raw plate footage
                    jsx_lines.append("// Raw plate footage")
                    if not raw_plate_is_abs:
                        jsx_lines.append(
                            "var _rawDir = (new File($.fileName))"
                            ".parent;")
                        jsx_lines.append(
                            "var rawFile = new File("
                            "_rawDir.fsName + '/' + '{}');"
                            .format(raw_plate_jsx))
                    else:
                        jsx_lines.append(
                            "var rawFile = File('{}');"
                            .format(raw_plate_jsx))
                    jsx_lines.append("var rawFootage;")
                    jsx_lines.append("if (!rawFile.exists) {")
                    jsx_lines.append(
                        "    rawFootage = app.project"
                        ".importPlaceholder("
                        "'RawPlatePH', {w}, {h}, {fps}, {dur});"
                        .format(w=raw_w, h=raw_h,
                                fps=fps, dur=duration))
                    jsx_lines.append("} else {")
                    jsx_lines.append(
                        "    var rawOpts = new ImportOptions();")
                    jsx_lines.append(
                        "    rawOpts.file = rawFile;")
                    jsx_lines.append(
                        "    rawOpts.sequence = true;")
                    jsx_lines.append(
                        "    rawOpts.importAs = "
                        "ImportAsType.FOOTAGE;")
                    jsx_lines.append(
                        "    rawFootage = app.project"
                        ".importFile(rawOpts);")
                    jsx_lines.append("};")
                    jsx_lines.append(
                        "rawFootage.pixelAspect = 1;")
                    jsx_lines.append(
                        "rawFootage.mainSource.conformFrameRate"
                        " = {};".format(fps))
                    jsx_lines.append(
                        "if (rawFootage.mainSource.hasAlpha) "
                        "rawFootage.mainSource.alphaMode = "
                        "AlphaMode.IGNORE;")
                    jsx_lines.append(
                        "rawFootage.parentFolder = platesFolder;")
                    jsx_lines.append("")

                    # Add raw plate as bottom layer
                    jsx_lines.append(
                        "var rawLayer = outerComp.layers.add("
                        "rawFootage, {});".format(duration))
                    jsx_lines.append("rawLayer.startTime = 0;")
                    jsx_lines.append("")

                    # Add work comp as top layer, scaled to fit
                    jsx_lines.append(
                        "var workLayer = outerComp.layers.add("
                        "comp, {});".format(duration))
                    jsx_lines.append("workLayer.startTime = 0;")
                    scale_x = raw_w / float(comp_width) * 100.0
                    scale_y = raw_h / float(comp_height) * 100.0
                    jsx_lines.append(
                        "workLayer.property('Transform')"
                        ".property('Scale')"
                        ".setValue([{sx}, {sy}]);"
                        .format(sx=round(scale_x, 4),
                                sy=round(scale_y, 4)))
                    jsx_lines.append("")

                    # Apply redistort mesh warp to work layer so it
                    # matches the distorted raw plate underneath.
                    if stmap_undistort:
                        redistort_ffx = (
                            "{}_mesh_warp_apply_LD_{}.ffx"
                            .format(scene_base, v_str))
                        jsx_lines.append(
                            "// Redistort mesh warp on work layer")
                        jsx_lines.append(
                            "var _rdDir = (new File($.fileName))"
                            ".parent;")
                        jsx_lines.append(
                            "var rdFfx = new File("
                            "_rdDir.fsName + '/' + '{}');"
                            .format(self._escape_jsx_string(
                                redistort_ffx)))
                        jsx_lines.append(
                            "if (rdFfx.exists) {")
                        jsx_lines.append(
                            "    workLayer.applyPreset(rdFfx);")
                        # Rename the Mesh Warp effect to "distort"
                        # in the Effect Controls panel.
                        jsx_lines.append(
                            "    for (var i_wl = "
                            "workLayer.Effects.numProperties; "
                            "i_wl >= 1; i_wl--) {")
                        jsx_lines.append(
                            "        var ef_wl = "
                            "workLayer.Effects.property(i_wl);")
                        jsx_lines.append(
                            "        if (ef_wl.matchName == "
                            "'ADBE Mesh Warp') "
                            "{ ef_wl.name = 'distort'; break; }")
                        jsx_lines.append("    }")
                        jsx_lines.append("}")
                        jsx_lines.append("")
                else:
                    sys.stderr.write(
                        LOG_PREFIX + " Raw plate resolution "
                        "could not be read  -- skipping outer "
                        "comp.\n")

            # Footer  -- open the outermost comp in the viewer
            footer = self._jsx_footer()
            if has_outer_comp:
                footer = [
                    line.replace("comp.selected",
                                 "outerComp.selected")
                        .replace("comp.openInViewer",
                                 "outerComp.openInViewer")
                    for line in footer]
            jsx_lines.extend(footer)

            # Write JSX file
            # UTF-8: a scene name in a // comment can hold any
            # character; string literals are already ASCII-escaped.
            with open(jsx_path, "w", encoding="utf-8") as f:
                f.write("\n".join(jsx_lines))

            return True
        except Exception as e:
            self._log_error("JSX", e)
            return False

    # Node-name → asset-key mapping for the bundled Nuke template
    # (templates/ud_qc_v02_.nk). Any Read/ReadGeo/Camera node whose
    # `name` knob isn't in this map is left untouched at generation
    # time. dc_* nodes are the STMap Double-Check section, cs_* the
    # comp-starter section.
    _NK_NODE_TO_ASSET = {
        "raw_plate": "raw_plate",
        "ud_plate":  "ud_plate",
        "rd_stmap":  "stmap_redistort",
        "ud_stmap":  "stmap_undistort",
        "playblast": "playblast",
        "alembic":   "alembic",
        "Camera1":   "alembic",
        "dc_raw_plate": "raw_plate",
        "dc_ud_plate":  "ud_plate",
        "dc_rd_stmap":  "stmap_redistort",
        "dc_ud_stmap":  "stmap_undistort",
        "cs_raw_plate": "raw_plate",
        "cs_rd_stmap":  "stmap_redistort",
    }
    # Reformat-name → asset-key whose dimensions drive the `format`
    # knob. Names follow a `set_<element>_res` convention defined in
    # the template. set_HD is intentionally absent — it's a fixed
    # 1920x1080 delivery downscale.
    _NK_REFORMAT_TO_ASSET = {
        "set_plate_res":     "raw_plate",
        "set_plate_res2":    "raw_plate",
        "set_ud_plate_res":  "ud_plate",
        "set_ud_stmap_res":  "ud_stmap",
        "set_ud_stmap_res2": "ud_stmap",
        "set_dc_plate_res":  "raw_plate",
        "set_cs_plate_res":  "raw_plate",
    }
    # Reformats that sit in front of a redistort STMap and take a
    # UD-res image. 3DE STMaps keep the plate size as their format
    # (overscan lives in the bbox), so for 3DE these are enabled and
    # set to raw plate dims (resize none, centered, preserve bbox);
    # for SynthEyes they stay disabled as the template ships them.
    _NK_3DE_PRE_REDISTORT_REFORMATS = frozenset({
        "set_ud_stmap_res2", "set_dc_plate_res",
    })
    # Image-sequence Reads: file frame numbers equal timeline frame
    # numbers (e.g. raw_plate_1001.exr -> raw_plate_1195.exr), so
    # first/last/origfirst/origlast are rewritten to start/end_frame.
    _NK_SEQUENCE_NODES = frozenset({
        "raw_plate", "ud_plate",
        "dc_raw_plate", "dc_ud_plate", "cs_raw_plate",
    })
    # Movie Reads: the file's internal frames are 1..N regardless of
    # the shot's timeline range, so last/origlast are rewritten to
    # the shot's frame count, not its end frame. A separate
    # TimeOffset node (see _NK_TIME_OFFSET_NODES) handles the
    # timeline shift.
    _NK_MOVIE_NODES = frozenset({
        "playblast",
    })
    # All TimeOffset nodes are treated as "shift the upstream movie
    # to the shot's start frame": time_offset = start_frame - 1.
    # Matched by node type rather than name so a non-1001 start
    # frame doesn't leave a misleading template-baked label behind.
    # Write-node name → suffix appended to the .nk's basename to
    # form a default output filename in the same folder as the .nk.
    # Write nodes whose names aren't here are left untouched.
    _NK_WRITE_DEFAULTS = {
        "Write1": "_nukeQC.mov",
    }
    # Knobs Nuke creates dynamically on Camera3 / ReadGeo2 when an
    # alembic loads. They're saved back into the .nk on re-save and
    # then complain on reload if the node's current state doesn't
    # match ("could not find knob X"). Stripping them at generation
    # time leaves Nuke free to recreate them with current alembic
    # state -- no warnings, no functional loss.
    _NK_ALEMBIC_DYNAMIC_KNOBS = frozenset({
        "fbx_node_name",
        "frame_rate",
        "use_frame_rate",
        "frame_offset",
        "lock_frame_offset",
        "read_on_each_frame",
        "use_geometry_colors",
        "scene_view",
        "all_objects",
    })

    @staticmethod
    def _nk_relpath(asset_path, nk_dir):
        """Return a forward-slashed path relative to the .nk's
        directory.

        Plain relative paths in a .nk resolve against the Root
        node's ``project_directory``. ``_rewrite_nk_root`` sets
        that knob to ``[python {nuke.script_directory()}]``, so
        the plain relative form anchors at the script's own
        directory and works for every node type -- including
        readers that evaluate the ``file`` knob before any Tcl
        substitution wrapped into the value itself (ReadGeo2
        alembic, FFmpeg movie reader). Moving the export
        folder, including across drives or platforms, keeps
        every reference valid as long as the relative layout
        is preserved.

        Falls back to a forward-slashed absolute path when
        relpath isn't possible (e.g. different drives on
        Windows at export time).
        """
        try:
            rel = os.path.relpath(asset_path, nk_dir)
        except ValueError:
            return os.path.abspath(asset_path).replace("\\", "/")
        return rel.replace("\\", "/")

    @staticmethod
    def _to_nuke_seq_pattern(path):
        """Normalize an image-sequence path to Nuke's ``####`` form.

        - Existing ``####`` tokens are kept as-is.
        - ``%04d``/``%0Nd`` printf tokens are rewritten to N hashes.
        - A concrete trailing frame number (``name_1001.exr`` or
          ``name.1001.exr``) is rewritten to ``name_####.exr``.
        - Anything else (single-file assets, unrecognized layouts)
          is returned unchanged.
        """
        if not path:
            return path
        directory, base = os.path.split(path)
        if "#" in base:
            return path
        m = re.search(r"%0(\d+)d", base)
        if m:
            base = base[:m.start()] + ("#" * int(m.group(1))) + base[m.end():]
            return os.path.join(directory, base) if directory else base
        m = re.match(
            r"^(.+?)([._])(\d+)(\.[A-Za-z0-9]+)$", base)
        if m:
            stem, sep, digits, ext = m.groups()
            base = stem + sep + ("#" * len(digits)) + ext
            return os.path.join(directory, base) if directory else base
        return path

    @staticmethod
    def _alembic_geo_paths_for_nk(geo_roots):
        """Return Nuke-style alembic shape paths for a ReadGeo2's
        ``scene_view`` knob.

        For each Maya geo root, every mesh shape underneath is
        captured as ``/root/<DAG-with-/-separators>``. This mirrors
        what Nuke's ``createScenefileBrowser`` writes when an
        artist loads the .abc by hand, so a generated .nk renders
        the geometry without an extra reload step.
        """
        paths = []
        seen = set()
        for r in geo_roots or []:
            if not r or not cmds.objExists(r):
                continue
            shapes = cmds.listRelatives(
                r, allDescendents=True, type="mesh",
                fullPath=True) or []
            for s in shapes:
                if s in seen:
                    continue
                seen.add(s)
                paths.append("/root" + s.replace("|", "/"))
        return paths

    @staticmethod
    def _read_alembic_mesh_paths(abc_path):
        """Walk an Alembic archive and return Nuke-style scene_view
        paths (``/root/<archive path>``) for every IPolyMesh / ISubD.

        Uses the Alembic Python module shipped with Maya/Nuke. This
        is the authoritative source for scene_view items because it
        sees exactly what Nuke's alembic reader will see — namespace
        characters, shape vs transform layout, AbcExport root flags,
        etc. — so the resulting items always match the file.

        Returns [] if the module isn't importable, the file is
        missing, or the archive can't be read.
        """
        if not abc_path or not os.path.isfile(abc_path):
            return []
        try:
            from alembic import Abc, AbcGeom
        except Exception:
            return []
        try:
            archive = Abc.IArchive(str(abc_path))
            top = archive.getTop()
        except Exception:
            return []
        paths = []
        seen = set()

        def _is_mesh(meta):
            try:
                if AbcGeom.IPolyMesh.matches(meta):
                    return True
            except Exception:
                pass
            try:
                if AbcGeom.ISubD.matches(meta):
                    return True
            except Exception:
                pass
            return False

        def _walk(obj, prefix):
            try:
                n = obj.getNumChildren()
            except Exception:
                return
            for i in range(n):
                try:
                    child = obj.getChild(i)
                    child_path = prefix + "/" + child.getName()
                    meta = child.getMetaData()
                except Exception:
                    continue
                if _is_mesh(meta) and child_path not in seen:
                    seen.add(child_path)
                    paths.append("/root" + child_path)
                _walk(child, child_path)

        _walk(top, "")
        return paths

    @staticmethod
    def _build_nk_scene_view_lines(item_paths):
        """Build the multi-line ``scene_view {...}`` knob lines for
        a ReadGeo2, with every item pre-selected. Returns a list of
        .nk text lines (no trailing newlines), or [] if there are
        no items to write.
        """
        if not item_paths:
            return []
        n = len(item_paths)
        lines = [" scene_view {", "  {0}", "  imported:"]
        for i in range(n):
            lines.append("  {}".format(i))
        lines.append("  selected:")
        lines.append("  {}".format(n))
        for i in range(n):
            lines.append("  {}".format(i))
        lines.append("  items:")
        for p in item_paths:
            lines.append("  " + p)
        lines.append(" }")
        return lines

    def export_nk(self, file_path, template_path,
                  raw_plate=None, ud_plate=None,
                  stmap_undistort=None, stmap_redistort=None,
                  alembic=None, playblast=None,
                  start_frame=None, end_frame=None,
                  plate_width=None, plate_height=None,
                  raw_plate_dims=None, ud_plate_dims=None,
                  alembic_geo_paths=None, stmaps_3de=False):
        """Generate a Nuke .nk script from the bundled template.

        Rewrites Read/ReadGeo/Camera node `file` paths (relative to
        the .nk's folder, forward-slashed), per-Read frame ranges
        for sequence nodes, the per-Read `format` knob,
        `set_<element>_res` Reformat `format` knobs, and the
        project-level Root node's format/first_frame/last_frame/
        name. Any node with a name not in `_NK_NODE_TO_ASSET` /
        `_NK_REFORMAT_TO_ASSET` is left untouched.

        plate_width/plate_height drive the Root node's format.
        raw_plate_dims and ud_plate_dims (each a `(w, h)` tuple)
        drive the per-Read format and the `set_<element>_res`
        Reformats; rd_stmap follows raw_plate dims and ud_stmap
        follows ud_plate dims. When either is missing the
        corresponding Reads/Reformats are left as the template
        had them.

        stmaps_3de=True marks the STMaps as 3DEqualizer exports: the
        `_NK_3DE_PRE_REDISTORT_REFORMATS` are enabled and set to
        raw_plate_dims. False (SynthEyes) leaves them as authored.

        Missing assets (None / empty) leave the corresponding Read
        node's `file` knob blank — Nuke will report a missing file
        and the artist can repoint or delete the node.
        """
        # Build the diagnostic context up front so every failure
        # path can echo it to the Script Editor for support.
        ctx = {
            "tool_version": TOOL_VERSION,
            "output_nk": file_path,
            "output_dir_exists": os.path.isdir(
                os.path.dirname(file_path)) if file_path else None,
            "template": template_path,
            "template_isfile": (bool(template_path)
                                and os.path.isfile(template_path or "")),
            "template_size": (os.path.getsize(template_path)
                              if template_path
                              and os.path.isfile(template_path)
                              else None),
            "raw_plate": raw_plate,
            "ud_plate": ud_plate,
            "stmap_undistort": stmap_undistort,
            "stmap_redistort": stmap_redistort,
            "alembic": alembic,
            "playblast": playblast,
            "start_frame": start_frame,
            "end_frame": end_frame,
            "plate_width": plate_width,
            "plate_height": plate_height,
            "raw_plate_dims": raw_plate_dims,
            "ud_plate_dims": ud_plate_dims,
            "stmaps_3de": stmaps_3de,
        }
        current_block = "<pre-parse>"

        def _dump(reason, exc=None):
            div = "=" * 64
            buf = ["", div,
                   "  Export Genie {} -- NUKE FAILED".format(TOOL_VERSION),
                   div,
                   "  Reason          : {}".format(reason),
                   "  Last block seen : {}".format(current_block),
                   "",
                   "  Context:"]
            for k in (
                "tool_version", "output_nk", "output_dir_exists",
                "template", "template_isfile", "template_size",
                "raw_plate", "ud_plate",
                "stmap_undistort", "stmap_redistort",
                "alembic", "playblast",
                "start_frame", "end_frame",
                "plate_width", "plate_height",
                "raw_plate_dims", "ud_plate_dims", "stmaps_3de",
            ):
                buf.append("    {:<18} = {!r}".format(k, ctx.get(k)))
            buf.append("")
            if exc is not None:
                buf.append("  Traceback (most recent call last):")
                buf.append(traceback.format_exc().rstrip("\n"))
                buf.append("")
            buf.append(div)
            sys.stderr.write("\n".join(buf) + "\n\n")

        try:
            if not template_path:
                self.log("ERROR: Nuke template path is empty.")
                _dump("template path argument was empty/None")
                return False
            if not os.path.isfile(template_path):
                self.log(
                    "ERROR: Nuke template not found: {}".format(
                        template_path))
                _dump(
                    "template file does not exist or is not a "
                    "regular file")
                return False
            if not os.access(template_path, os.R_OK):
                self.log(
                    "ERROR: Nuke template is not readable: {}".format(
                        template_path))
                _dump("template file exists but is not readable")
                return False

            nk_dir = os.path.dirname(os.path.abspath(file_path))
            # Normalize sequence-class assets to Nuke's `####` form so
            # a concrete first-frame path doesn't make Nuke load just
            # one frame.
            assets = {
                "raw_plate": Exporter._to_nuke_seq_pattern(raw_plate),
                "ud_plate": Exporter._to_nuke_seq_pattern(ud_plate),
                "stmap_undistort": stmap_undistort,
                "stmap_redistort": stmap_redistort,
                "alembic": alembic,
                "playblast": playblast,
            }
            rel_paths = {}
            for k, v in assets.items():
                rel_paths[k] = self._nk_relpath(v, nk_dir) if v else ""

            # Per-Read dims: rd_stmap shares raw_plate's domain;
            # ud_stmap shares ud_plate's domain. Movies and geo
            # carry no static dims — the template's existing format
            # is correct for them.
            dims_by_asset = {
                "raw_plate": raw_plate_dims,
                "stmap_redistort": raw_plate_dims,
                "ud_plate": ud_plate_dims,
                "stmap_undistort": ud_plate_dims,
            }
            read_dims_by_block_name = {}
            for bn, asset in self._NK_NODE_TO_ASSET.items():
                if dims_by_asset.get(asset):
                    read_dims_by_block_name[bn] = dims_by_asset[asset]

            # Per-Reformat dims: looked up by `set_<element>_res` name.
            reformat_dims_by_block_name = {}
            for rfn, asset in self._NK_REFORMAT_TO_ASSET.items():
                if asset in ("raw_plate",) and raw_plate_dims:
                    reformat_dims_by_block_name[rfn] = raw_plate_dims
                elif asset in ("ud_plate", "ud_stmap") and ud_plate_dims:
                    reformat_dims_by_block_name[rfn] = ud_plate_dims
            if stmaps_3de and raw_plate_dims:
                for rfn in self._NK_3DE_PRE_REDISTORT_REFORMATS:
                    reformat_dims_by_block_name[rfn] = raw_plate_dims

            with open(template_path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()

            # Top-level node block: NodeType { at column 0, ending } at col 0.
            block_start_re = re.compile(r"^([A-Z][A-Za-z0-9_]*) \{$")
            name_re = re.compile(r"^ name (\S+)\s*$")

            out_lines = []
            i = 0
            n = len(lines)
            while i < n:
                line = lines[i]
                m = block_start_re.match(line)
                if not m:
                    out_lines.append(line)
                    i += 1
                    continue

                node_type = m.group(1)
                block = [line]
                i += 1
                while i < n:
                    bl = lines[i]
                    block.append(bl)
                    i += 1
                    if bl.startswith("}"):
                        break

                # Identify block by its `name` knob.
                block_name = None
                for bl in block:
                    nm = name_re.match(bl)
                    if nm:
                        block_name = nm.group(1)
                        break
                current_block = "{} (name={})".format(
                    node_type, block_name)

                if node_type == "Root":
                    out_lines.extend(self._rewrite_nk_root(
                        block, file_path, start_frame, end_frame,
                        plate_width, plate_height, self._get_fps()))
                elif (node_type in ("Camera3", "ReadGeo2")
                      or block_name in self._NK_NODE_TO_ASSET):
                    # Alembic-bound nodes route by node type so a
                    # renamed Camera3 / ReadGeo2 in the template still
                    # resolves to the alembic asset; everything else
                    # (raw_plate, ud_plate, rd_stmap, ud_stmap,
                    # playblast) routes by the `name` knob.
                    if node_type in ("Camera3", "ReadGeo2"):
                        asset_key = "alembic"
                    else:
                        asset_key = self._NK_NODE_TO_ASSET[block_name]
                    is_seq = block_name in self._NK_SEQUENCE_NODES
                    is_movie = block_name in self._NK_MOVIE_NODES
                    asset_dims = read_dims_by_block_name.get(block_name)
                    sv_lines = (
                        Exporter._build_nk_scene_view_lines(
                            alembic_geo_paths)
                        if (node_type == "ReadGeo2"
                            and alembic_geo_paths)
                        else None)
                    out_lines.extend(self._rewrite_nk_read_block(
                        block, rel_paths[asset_key],
                        is_seq, is_movie,
                        start_frame, end_frame,
                        asset_dims=asset_dims,
                        node_type=node_type,
                        scene_view_lines=sv_lines))
                elif node_type == "Write":
                    # Substitute file knob if this Write has a
                    # default; either way strip OCIO knobs. The
                    # plain relative form resolves against
                    # Root.project_directory (set to the .nk's
                    # own folder), so renders land next to the
                    # .nk regardless of which drive or platform
                    # it lives on.
                    if block_name in self._NK_WRITE_DEFAULTS:
                        suffix = self._NK_WRITE_DEFAULTS[block_name]
                        nk_stem = os.path.splitext(
                            os.path.basename(file_path))[0]
                        rel = nk_stem + suffix
                    else:
                        rel = None
                    out_lines.extend(self._rewrite_nk_write_block(
                        block, rel, self._get_fps()))
                elif node_type == "TimeOffset":
                    out_lines.extend(self._rewrite_nk_time_offset_block(
                        block, start_frame))
                elif node_type == "Reformat":
                    if (stmaps_3de and block_name
                            in self._NK_3DE_PRE_REDISTORT_REFORMATS):
                        block = [bl for bl in block
                                 if bl != " disable true"]
                    out_lines.extend(self._rewrite_nk_reformat_block(
                        block, reformat_dims_by_block_name.get(
                            block_name)))
                else:
                    out_lines.extend(block)

            current_block = "<write output>"
            try:
                if not os.path.isdir(nk_dir):
                    os.makedirs(nk_dir)
            except Exception as mk_e:
                _dump(
                    "could not create output directory '{}': {}".format(
                        nk_dir, mk_e),
                    exc=mk_e)
                return False
            try:
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write("\n".join(out_lines))
                    f.write("\n")
            except Exception as wr_e:
                _dump(
                    "could not write .nk to '{}': {}".format(
                        file_path, wr_e),
                    exc=wr_e)
                return False
            return True
        except Exception as e:
            _dump("unhandled exception in export_nk: " + repr(e), exc=e)
            self._log_error("Nuke", e)
            return False

    @staticmethod
    def _rewrite_nk_root(block, nk_path, start_frame, end_frame,
                         plate_w, plate_h, fps):
        """Rewrite Root node knobs: name, project_directory, fps,
        format, first/last_frame, frame.

        ``fps`` is the host Maya scene's rate.  The templates were
        authored on a 24 fps show and carry no ``fps`` knob at all,
        which leaves a generated script at Nuke's own 24 default --
        wrong project rate, and a wrong-rate QC render out of the
        Write node, on any show that isn't 24.  The knob is written
        unconditionally so the script always matches the scene.

        ``project_directory`` is forced to
        ``[python {nuke.script_directory()}]`` so every plain
        relative path in the script resolves against the .nk's
        own folder. This is what makes the export portable
        across drives and platforms -- relocate the folder and
        Nuke still finds the assets without any path edits,
        whether the script is opened on Windows or Mac.

        Any pre-existing ``onScriptLoad`` line in the template
        is stripped so an authored callback can't fight Nuke's
        natural alembic loading path. The previous version
        installed a reload+setSelectedItems callback to
        compensate for an empty ``scene_view``; the ReadGeo2
        block is now authored with a fully populated
        ``scene_view`` (matching what ``createScenefileBrowser``
        writes), so the callback is no longer needed and was
        implicated in script-load crashes.
        """
        # Backslash-escaped brackets/braces so Nuke stores the
        # literal Tcl expression on the knob and re-evaluates it
        # each load (rather than resolving once at parse time).
        proj_dir_line = (
            ' project_directory '
            '"\\[python \\{nuke.script_directory()\\}\\]"')
        fps_line = " fps {:g}".format(fps)
        out = []
        abs_nk = os.path.abspath(nk_path).replace("\\", "/")
        owned_emitted = False
        for ln in block:
            if ln.startswith(" name "):
                # Quoted, with Tcl's specials escaped: a bare path with
                # a space (or brackets) misparses when Nuke loads it.
                out.append(' name "{}"'.format(
                    re.sub(r'([\\"\[\]$])', r"\\\1", abs_nk)))
                out.append(proj_dir_line)
                out.append(fps_line)
                owned_emitted = True
            elif ln.startswith(" project_directory "):
                # Drop any template-authored value -- we own this knob.
                continue
            elif ln.startswith(" fps "):
                # Same: the scene's rate wins over the template's.
                continue
            elif ln.startswith(" format ") and plate_w and plate_h:
                out.append(Exporter._format_line_for(plate_w, plate_h))
            elif ln.startswith(" first_frame ") and start_frame is not None:
                out.append(" first_frame {}".format(int(start_frame)))
            elif ln.startswith(" last_frame ") and end_frame is not None:
                out.append(" last_frame {}".format(int(end_frame)))
            elif ln.startswith(" frame ") and start_frame is not None:
                out.append(" frame {}".format(int(start_frame)))
            elif ln.startswith(" onScriptLoad "):
                continue  # strip any template-authored callback
            else:
                out.append(ln)
        if not owned_emitted:
            # Defensive: template lacked a `name` line. Insert
            # before the closing brace, or append if absent.
            if out and out[-1].startswith("}"):
                out.insert(len(out) - 1, proj_dir_line)
                out.insert(len(out) - 1, fps_line)
            else:
                out.append(proj_dir_line)
                out.append(fps_line)
        return out

    @staticmethod
    def _rewrite_nk_write_block(block, rel_path, fps):
        """Rewrite the `file` knob on a Write block to a default
        path relative to the .nk (only when rel_path is not None),
        retime an explicit `mov64_fps` to the scene rate, and strip
        OCIO display/view/colorspace knobs whose values are tied to
        a specific OCIO config.

        ``mov64_fps`` is rewritten only where the template already
        carries it.  The shipped templates don't -- the writer is
        left inheriting the Root `fps` that _rewrite_nk_root now
        sets -- and inventing the knob here would risk the same
        "could not find knob" complaint on load that the stripped
        OCIO knobs and _NK_ALEMBIC_DYNAMIC_KNOBS exist to avoid.
        Re-authoring a template with an explicit writer fps stays
        supported: the scene's rate wins over the baked value.

        The template was authored with `display ACES`, `view sRGB`,
        `ocioColorspace scene_linear` baked in -- those names don't
        exist in every artist's OCIO config and Nuke warns
        "Bad value for display: ACES" on load. Removing them lets
        Nuke fall back to the current config's defaults; the artist
        can set the right values per-shot.
        """
        strip = ("display", "view", "ocioColorspace")
        out = []
        for ln in block:
            if rel_path is not None and ln.startswith(" file "):
                # Quote the value -- Tcl-expression paths contain
                # spaces and brackets that Nuke's parser splits on.
                out.append(' file "{}"'.format(rel_path))
                continue
            if ln.startswith(" mov64_fps "):
                out.append(" mov64_fps {:g}".format(fps))
                continue
            stripped = False
            for k in strip:
                if ln.startswith(" " + k + " "):
                    stripped = True
                    break
            if stripped:
                continue
            out.append(ln)
        return out

    # Common dims Nuke ships with a built-in format name. Reusing
    # the canonical name keeps the .nk consistent with the template
    # (which already references HD_1080 / UHD_4K) and avoids two
    # registered formats sharing the same dims under different
    # names.
    _NK_BUILTIN_FORMAT_NAMES = {
        (1920, 1080): "HD_1080",
        (1280, 720):  "HD_720",
        (3840, 2160): "UHD_4K",
        (4096, 2160): "DCI_4K",
        (2048, 1080): "DCI_2K",
    }

    @staticmethod
    def _format_line_for(plate_w, plate_h, name=None):
        """Return a Nuke format-knob line for the given dimensions.

        Format `name` defaults to the matching Nuke built-in (e.g.
        HD_1080, UHD_4K) when the dims are well-known, otherwise to
        a dims-derived identifier (`plate_<w>x<h>`). Either way,
        every node referencing the same (w, h) registers as the
        same Nuke format. Reusing a single name like "plate" across
        nodes with different dims (or even across multiple emissions
        of the same dims) makes Nuke warn about a duplicate format
        and silently rename later instances to plate1, plate2, etc.
        """
        w, h = int(plate_w), int(plate_h)
        if name is None:
            name = (Exporter._NK_BUILTIN_FORMAT_NAMES.get((w, h))
                    or "plate_{}x{}".format(w, h))
        return (' format "{w} {h} 0 0 {w} {h} 1 {n}"'
                .format(w=w, h=h, n=name))

    @staticmethod
    def _rewrite_nk_read_block(block, rel_path, is_sequence, is_movie,
                               start_frame, end_frame,
                               asset_dims=None, node_type=None,
                               scene_view_lines=None):
        """Rewrite `file` (and optionally frame range / format) on a
        Read/ReadGeo/Camera block.

        For image sequences (is_sequence=True) the frame fields use
        the shot's timeline range. For movie files (is_movie=True)
        the frame fields use the movie's file-internal range
        (1..N where N=end-start+1). For other Reads (alembic, etc.)
        only the `file` knob is touched.

        For Camera3 / ReadGeo2 blocks, alembic-dynamic knobs are
        stripped (see _NK_ALEMBIC_DYNAMIC_KNOBS) so Nuke recreates
        them from the live alembic state on load.

        asset_dims, when provided as ``(w, h)``, replaces every
        hardcoded ``format "..."`` line in the block with the
        asset's actual exported dimensions, so each Read's format
        matches the file Nuke will load.

        The block's ``name`` knob is left as the template authored
        it (e.g. ``rd_stmap``, ``ud_plate``). Nuke's DAG tile shows
        the role-name on top and the file basename below, which
        gives both the asset role and the actual clip in two
        distinct lines; rewriting the name to the basename made
        both lines display the same text and looked duplicated.
        """
        # Movie file-internal range. Frame count = (end-start+1).
        movie_last = None
        if (is_movie and start_frame is not None
                and end_frame is not None):
            movie_last = max(1, int(end_frame) - int(start_frame) + 1)
        dyn_knobs = Exporter._NK_ALEMBIC_DYNAMIC_KNOBS
        # Match knob lines like ` <knob_name> ...` at single-space indent.
        knob_re = re.compile(r"^ ([a-zA-Z_][a-zA-Z0-9_]*) ")

        out = []
        # ReadGeo2 alembic: author the block from scratch using the
        # canonical knob set Nuke writes via createScenefileBrowser.
        # Patching the templated knobs line-by-line has historically
        # left the node in a half-loaded state where the viewport
        # stayed empty even with `all_objects=true`; emitting the same
        # text Nuke would write itself avoids that whole class of bug.
        if node_type == "ReadGeo2":
            return Exporter._author_nk_readgeo_block(
                block, rel_path, start_frame, end_frame,
                scene_view_lines)
        if node_type == "Camera3":
            return Exporter._author_nk_camera3_block(
                block, rel_path, start_frame, end_frame)
        file_path_for_knob = rel_path
        for ln in block:
            knob_match = knob_re.match(ln)
            if knob_match and knob_match.group(1) in dyn_knobs:
                continue  # strip alembic-dynamic knob
            if asset_dims and ln.startswith(' format "'):
                out.append(Exporter._format_line_for(*asset_dims))
                continue
            if ln.startswith(" file "):
                if file_path_for_knob:
                    out.append(' file "{}"'.format(file_path_for_knob))
                else:
                    out.append(' file ""')
            elif is_sequence and ln.startswith(" first ") \
                    and start_frame is not None:
                out.append(" first {}".format(int(start_frame)))
            elif is_sequence and ln.startswith(" last ") \
                    and end_frame is not None:
                out.append(" last {}".format(int(end_frame)))
            elif is_sequence and ln.startswith(" origfirst ") \
                    and start_frame is not None:
                out.append(" origfirst {}".format(int(start_frame)))
            elif is_sequence and ln.startswith(" origlast ") \
                    and end_frame is not None:
                out.append(" origlast {}".format(int(end_frame)))
            elif is_movie and (ln.startswith(" first ")
                               or ln.startswith(" last ")
                               or ln.startswith(" origfirst ")
                               or ln.startswith(" origlast ")):
                # ffmpeg can drop trailing frames during encode, so
                # the .nk's calculated last/origlast (end-start+1)
                # often exceeds the actual file frame count and Nuke
                # errors when seeking past EOF. Drop these lines and
                # let Nuke auto-detect the movie's real range from
                # the file header.
                continue
            else:
                out.append(ln)
        return out

    @staticmethod
    def _author_nk_readgeo_block(template_block, file_path,
                                 start_frame, end_frame,
                                 scene_view_lines):
        """Build a canonical ReadGeo2 block from scratch.

        The bundled-template ReadGeo2 is consulted only for layout
        knobs (``name``, ``xpos``, ``ypos``, ``inputs``, ``selected``);
        every functional knob is overwritten with the values Nuke
        writes when an artist drag-drops the .abc through
        ``createScenefileBrowser``. ``scene_view_lines`` (when
        provided) is the multi-line knob produced by
        ``_build_nk_scene_view_lines``.

        Knob order matches what Nuke writes itself: ``inputs`` first,
        then functional knobs, then ``scene_view``, then the
        node-identity / layout knobs (``name``, ``xpos``, ``ypos``,
        ``selected``). The order isn't load-bearing for Nuke's
        parser, but matching the canonical layout makes diffs
        against a hand-imported .nk readable.
        """
        keep_match = lambda ln, key: (
            ln == " " + key
            or ln.startswith(" " + key + " "))
        inputs_line = next(
            (ln for ln in template_block if keep_match(ln, "inputs")),
            None)
        identity_keys = ("name", "xpos", "ypos", "selected")
        identity_lines = [
            ln for ln in template_block
            if any(keep_match(ln, k) for k in identity_keys)
        ]
        out = ["ReadGeo2 {"]
        # Only emit `inputs` when the template authored it. Forcing
        # `inputs 0` here would break the .nk's stack-based wiring:
        # ReadGeo2's default is 1 (it consumes the upstream Wireframe),
        # and dropping that to 0 cascades into ScanlineRender / STMap
        # picking up the wrong neighbours from the parse stack.
        if inputs_line is not None:
            out.append(inputs_line)
        if file_path:
            out.append(' file "{}"'.format(file_path))
        else:
            out.append(' file ""')
        out.append(" read_on_each_frame true")
        out.append(" use_geometry_colors false")
        if start_frame is not None:
            out.append(" range_first 0")
        if end_frame is not None:
            out.append(" range_last {}".format(int(end_frame)))
        if scene_view_lines:
            out.extend(scene_view_lines)
        out.extend(identity_lines)
        out.append("}")
        return out

    @staticmethod
    def _author_nk_camera3_block(template_block, file_path,
                                 start_frame, end_frame):
        """Build a canonical Camera3 block from scratch.

        The bundled-template Camera3 is consulted only for layout
        knobs (``name``, ``xpos``, ``ypos``, ``inputs``, ``selected``);
        every functional knob is emitted from a fixed canonical set
        so a hand-edited or Nuke-saved template can't carry stale
        animation curves, baked focal/aperture values, or fbx-look
        rig knobs into the export. Mac and Windows both load the
        alembic cleanly because the .nk only contains what Nuke
        itself would write for a fresh alembic-bound Camera3.

        Frame range is intentionally NOT emitted: Camera3 has no
        ``range_first`` / ``range_last`` knobs (those live on
        ReadGeo2). With ``read_from_file true`` Nuke takes the
        camera animation range straight from the alembic.
        """
        keep_match = lambda ln, key: (
            ln == " " + key
            or ln.startswith(" " + key + " "))
        inputs_line = next(
            (ln for ln in template_block if keep_match(ln, "inputs")),
            None)
        identity_keys = ("name", "xpos", "ypos", "selected")
        identity_lines = [
            ln for ln in template_block
            if any(keep_match(ln, k) for k in identity_keys)
        ]
        out = ["Camera3 {"]
        if inputs_line is not None:
            out.append(inputs_line)
        out.append(" read_from_file true")
        if file_path:
            out.append(' file "{}"'.format(file_path))
        else:
            out.append(' file ""')
        out.extend(identity_lines)
        out.append("}")
        return out

    @staticmethod
    def _rewrite_nk_reformat_block(block, dims):
        """Rewrite a `set_<element>_res` Reformat's `format` knob to
        the named element's actual exported dimensions.

        ``dims`` is a ``(w, h)`` tuple supplied by the caller for
        Reformats whose name maps to a known asset (see
        ``_NK_REFORMAT_TO_ASSET``). Reformats not in that map (e.g.
        ``set_HD``, the 1920x1080 delivery downscale) are passed in
        with ``dims=None`` and left untouched.

        A Reformat that uses ``resize none, pbb true`` and has no
        explicit ``format`` knob in the template is given one so the
        artist can see exactly which resolution is in effect.
        """
        if not dims:
            return block
        # Replace existing format line, or insert one before the
        # closing brace if the template didn't include one.
        out = []
        seen_format = False
        for ln in block:
            if ln.startswith(' format "'):
                out.append(Exporter._format_line_for(*dims))
                seen_format = True
            else:
                out.append(ln)
        if not seen_format and out and out[-1].startswith("}"):
            out.insert(len(out) - 1, Exporter._format_line_for(*dims))
        return out

    @staticmethod
    def _rewrite_nk_time_offset_block(block, start_frame):
        """Rewrite a TimeOffset block so a movie with file-internal
        frames 1..N lands on the shot's start frame:
        time_offset = (start_frame - 1).

        Also rewrites the node's `name` knob to reflect the actual
        start frame (e.g. ``TimeOffset_ToStartAtFrame1010``) so a
        non-1001 shot doesn't leave the template's misleading
        ``...Frame1001`` label behind.
        """
        if start_frame is None:
            return block
        offset = int(start_frame) - 1
        new_name = "TimeOffset_ToStartAtFrame{}".format(int(start_frame))
        out = []
        seen_offset = False
        for ln in block:
            if ln.startswith(" time_offset "):
                out.append(" time_offset {}".format(offset))
                seen_offset = True
            elif ln.startswith(" name "):
                out.append(" name " + new_name)
            else:
                out.append(ln)
        # The bundled template only authors the `time` knob (input
        # time, not the offset), so `time_offset` is missing and the
        # node has no effect on the playblast position. Insert it
        # explicitly when absent.
        if not seen_offset and out and out[-1].startswith("}"):
            out.insert(len(out) - 1,
                       " time_offset {}".format(offset))
        elif not seen_offset:
            out.append(" time_offset {}".format(offset))
        return out


# ---------------------------------------------------------------------------
# PySide2/6 Stylesheet
# ---------------------------------------------------------------------------
def _app_font_px():
    """Return Maya's application font size in pixels."""
    app_font = QApplication.font()
    pt = app_font.pointSize()
    if pt > 0:
        try:
            screen = QApplication.primaryScreen()
            dpi = screen.logicalDotsPerInch() if screen else 96.0
        except Exception:
            dpi = 96.0
        return max(9, int(round(pt * dpi / 72.0)))
    return max(9, app_font.pixelSize())

def _scaled_px(val):
    """Return 'Npx' string offset from Maya's app font size.

    val is treated as a relative offset from a 12px baseline:
    val=12 → app font size, val=13 → +1px, val=11 → -1px, etc.
    """
    base = _app_font_px()
    return "{}px".format(max(1, base + (val - 12)))

def _build_stylesheet():
    """Build the UI stylesheet matching Maya's application font size."""
    base = _app_font_px()
    def px(val):
        """val is a 12px-baseline offset: 12→base, 13→base+1, etc."""
        return "{}px".format(max(1, base + (val - 12)))
    return """
QWidget {{
    background-color: #3a3a3a;
    color: #e0e0e0;
    font-size: {base};
}}
QGroupBox {{
    border: 1px solid #555;
    border-radius: 4px;
    margin-top: {grp_margin};
    padding: {grp_pad_top} 6px 8px 6px;
    font-weight: bold;
    font-size: {base_plus1};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 6px;
}}
QGroupBox::indicator {{
    width: {chk_size};
    height: {chk_size};
}}
QTabWidget::pane {{
    border: 1px solid #555;
    background-color: #3a3a3a;
}}
QTabBar::tab {{
    background-color: #444;
    color: #ccc;
    padding: 7px 16px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    margin-right: 3px;
    font-size: {base};
}}
QTabBar::tab:selected {{
    background-color: #3a3a3a;
    color: #e0e0e0;
    border-bottom: 2px solid #5dade2;
}}
QLineEdit, QSpinBox, QComboBox {{
    background-color: #2a2a2a;
    border: 1px solid #555;
    border-radius: 3px;
    padding: 4px 8px;
    color: #e0e0e0;
    font-size: {base};
}}
QPushButton {{
    background-color: #4a4a4a;
    border: 1px solid #555;
    border-radius: 3px;
    padding: 5px 14px;
    color: #e0e0e0;
    font-size: {base};
}}
QPushButton:hover {{
    background-color: #555;
}}
QPushButton:pressed {{
    background-color: #333;
}}
QPushButton#exportButton {{
    background-color: #339956;
    color: white;
    font-size: {base_plus2};
    font-weight: bold;
    border: none;
    border-radius: 4px;
    padding: 8px;
}}
QPushButton#exportButton:hover {{
    background-color: #3dae64;
}}
QPushButton#exportButton:pressed {{
    background-color: #2d8049;
}}
QProgressBar {{
    background-color: #2a2a2a;
    border: 1px solid #555;
    border-radius: 3px;
    text-align: center;
    color: #e0e0e0;
}}
QProgressBar::chunk {{
    background-color: #5dade2;
    border-radius: 2px;
}}
QTextEdit#logField {{
    background-color: #1e1e1e;
    color: #e0e0e0;
    font-family: "Consolas", "Monaco", "Courier New", monospace;
    font-size: {base_minus1};
    border: 1px solid #555;
    border-radius: 3px;
}}
QCheckBox {{
    spacing: 8px;
    padding: 2px 0;
    font-size: {base};
}}
QCheckBox::indicator {{
    width: {chk_size};
    height: {chk_size};
}}
QSlider::groove:horizontal {{
    height: 4px;
    background-color: #555;
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background-color: #5dade2;
    width: {slider_handle};
    height: {slider_handle};
    margin: -5px 0;
    border-radius: {slider_radius};
}}
QLabel {{
    font-size: {base_plus1};
}}
QScrollArea {{
    border: none;
}}
""".format(
        base=px(12),
        base_plus1=px(13),
        base_plus2=px(14),
        base_minus1=px(11),
        grp_margin=px(10),
        grp_pad_top=px(18),
        chk_size=px(14),
        slider_handle=px(14),
        slider_radius=px(7),
    )


# ---------------------------------------------------------------------------
# CollapsibleGroupBox
# ---------------------------------------------------------------------------
class CollapsibleGroupBox(QGroupBox):
    """QGroupBox that collapses/expands its content when the title is clicked."""

    def __init__(self, title="", parent=None):
        super(CollapsibleGroupBox, self).__init__(title, parent)
        self.setCheckable(True)
        self.setChecked(True)
        self._hidden_by_collapse = []
        self.toggled.connect(self._on_toggled)

    def _on_toggled(self, checked):
        if not checked:
            # Collapse: remember which children WE hide, so expanding
            # doesn't un-hide widgets that were intentionally hidden
            # (e.g. the +/- row buttons before a second row exists).
            # isHidden() reads the widget's own explicit flag, so the
            # record is order-independent.
            targets = [
                child for child in self.findChildren(QWidget)
                if (child.parent() == self
                    or child.parent().parent() == self)]
            self._hidden_by_collapse = [
                child for child in targets if not child.isHidden()]
            for child in targets:
                child.setVisible(False)
        else:
            for child in self._hidden_by_collapse:
                try:
                    child.setVisible(True)
                except Exception:
                    pass
            self._hidden_by_collapse = []


# ---------------------------------------------------------------------------
# ExportGenieWidget (PySide2/6 UI)
# ---------------------------------------------------------------------------
class ExportGenieWidget(MayaQWidgetDockableMixin, QWidget):
    """Main Export Genie UI  -- PySide2/6 dockable widget."""

    # Playblast Settings tab widgets captured by a preset. Each entry is
    # (attr_name, kind) where kind is "check" (QCheckBox), "spin"
    # (QSpinBox) or "color" (QPushButton carrying a ._color tuple).
    _PLAYBLAST_PRESET_FIELDS = (
        ("pb_aa16_cb", "check"),
        ("pb_raw_playblast_cb", "check"),
        ("pb_custom_vt_cb", "check"),
        ("pb_hud_overlay_cb", "check"),
        ("pb_wireframe_shader_cb", "check"),
        ("pb_motion_blur_cb", "check"),
        ("pb_wireframe_overlay_cb", "check"),
        ("pb_auto_qc_cam_cb", "check"),
        ("pb_bypass_clip_cb", "check"),
        ("pb_wireframe_opacity_spin", "spin"),
        ("pb_wireframe_color_btn", "color"),
        ("pb_checker_color_btn", "color"),
        ("pb_checker_scale_spin", "spin"),
        ("pb_checker_opacity_spin", "spin"),
    )

    def __init__(self, parent=None):
        super(ExportGenieWidget, self).__init__(parent)
        self.setObjectName("exportGenie")
        self.setWindowTitle("Export Genie  {}".format(TOOL_VERSION))
        self.setMinimumWidth(253)
        # Shared
        self.scene_info_label = None
        self.export_root_field = None
        self.export_name_field = None
        self.start_frame_spin = None
        self.end_frame_spin = None
        self.tpose_checkbox = None
        self.tpose_frame_spin = None
        self.log_field = None
        self.progress_bar = None
        self.progress_label = None
        self.cancel_btn = None
        # Export run state: see _take_scene_snapshot / _on_export
        self._scene_snapshot = None
        self._cancel_requested = False
        self._input_blocker = None
        self.tab_widget = None
        # Camera Track tab (ct_)
        self.ct_camera_entries = []
        self.ct_camera_layout = None
        self.ct_cam_minus_btn = None
        self.ct_geo_fields = []
        self.ct_geo_layout = None
        self.ct_minus_btn = None
        self.ct_obj_track_entries = []
        self.ct_obj_track_layout = None
        self.ct_obj_track_minus_btn = None
        self.ct_stmap_undistort_field = None
        self.ct_stmap_redistort_field = None
        self.ct_stmap_sy_checkbox = None
        self.ct_stmap_3de_checkbox = None
        self.ct_raw_plate_field = None
        self.ct_ma_checkbox = None
        self.ct_jsx_checkbox = None
        self.ct_fbx_checkbox = None
        self.ct_abc_checkbox = None
        self.ct_usd_checkbox = None
        self.ct_mov_checkbox = None
        self.ct_array_checkbox = None
        self.ct_nk_checkbox = None
        self.ct_skydome_checkbox = None
        # Playblast settings
        self.pb_raw_playblast_cb = None
        self.pb_custom_vt_cb = None
        self.pb_wireframe_shader_cb = None
        self.pb_aa16_cb = None
        self.pb_motion_blur_cb = None
        self.pb_hud_overlay_cb = None
        self.pb_auto_qc_cam_cb = None
        self.pb_bypass_clip_cb = None
        self.pb_checker_color_btn = None
        self.pb_checker_scale_spin = None
        self.pb_checker_opacity_spin = None
        self.pb_wireframe_opacity_spin = None
        self.pb_wireframe_color_btn = None
        self.preset_combo = None
        # Matchmove tab (mm_)
        self.mm_camera_entries = []
        self.mm_camera_layout = None
        self.mm_cam_plus_btn = None
        self.mm_cam_minus_btn = None
        self.mm_static_geo_fields = []
        self.mm_static_geo_layout = None
        self.mm_static_minus_btn = None
        self.mm_rig_geo_pairs = []
        self.mm_rig_geo_layout = None
        self.mm_minus_btn = None
        self.mm_ma_checkbox = None
        self.mm_fbx_checkbox = None
        self.mm_abc_checkbox = None
        self.mm_usd_checkbox = None
        self.mm_mov_checkbox = None
        # Face Track tab (ft_)
        self.ft_camera_entries = []
        self.ft_camera_layout = None
        self.ft_cam_plus_btn = None
        self.ft_cam_minus_btn = None
        self.ft_static_geo_entries = []
        self.ft_static_geo_layout = None
        self.ft_sg_plus_btn = None
        self.ft_sg_minus_btn = None
        self.ft_face_mesh_entries = []
        self.ft_face_mesh_layout = None
        self.ft_minus_btn = None
        self.ft_ma_checkbox = None
        self.ft_fbx_checkbox = None
        self.ft_abc_checkbox = None
        self.ft_usd_checkbox = None
        self.ft_mov_checkbox = None
        # Render preview state
        self._preview_buttons = []
        self._last_preview_tmp = None
        self._last_preview_comp_tmp = None
        # Progress tracking
        self._progress_total = 1
        self._progress_done = 0
        self._last_export_tab = TAB_CAMERA_TRACK
        # Scene jobs
        self._scene_jobs = []

        # Build the UI
        self._build_ui()
        self.setStyleSheet(_build_stylesheet())
        self._refresh_scene_info()

    # ------------------------------------------------------------------
    # Scene Jobs
    # ------------------------------------------------------------------

    def _register_scene_jobs(self):
        """Register Maya scriptJobs for scene events.

        Parented to the workspace control, so Maya kills them when the
        control is deleted (closed, or torn down by a relaunch). A
        docked widget gets no closeEvent, so unparented jobs leaked a
        set per launch, each calling into a deleted widget.
        """
        parent = {}
        if cmds.workspaceControl(WORKSPACE_CONTROL_NAME, exists=True):
            parent["parent"] = WORKSPACE_CONTROL_NAME
        for event in ("SceneOpened", "SceneSaved", "NewSceneOpened"):
            job_id = cmds.scriptJob(
                event=[event, self._refresh_scene_info], **parent)
            self._scene_jobs.append(job_id)

    def closeEvent(self, event):
        """Clean up on close when floating as a plain window."""
        self._cleanup_on_close()
        super(ExportGenieWidget, self).closeEvent(event)

    def dockCloseEventTriggered(self):
        """Clean up when the workspace control is closed (the docked
        case, where closeEvent never runs)."""
        self._cleanup_on_close()
        super(ExportGenieWidget, self).dockCloseEventTriggered()

    def _cleanup_on_close(self):
        """Remove preview temp folders and kill this widget's
        scriptJobs."""
        for d in (self._last_preview_tmp,
                  self._last_preview_comp_tmp):
            if d and os.path.isdir(d):
                try:
                    shutil.rmtree(d)
                except Exception:
                    pass
        for job_id in self._scene_jobs:
            try:
                if cmds.scriptJob(exists=job_id):
                    cmds.scriptJob(kill=job_id)
            except Exception:
                pass
        self._scene_jobs = []

    # ------------------------------------------------------------------
    # UI Builders
    # ------------------------------------------------------------------

    def _build_ui(self):
        """Build the complete widget tree."""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        content = QWidget()
        self._content_layout = QVBoxLayout(content)
        self._content_layout.setContentsMargins(8, 8, 8, 8)
        self._content_layout.setSpacing(6)

        self._build_support_row()
        self._build_scene_info()
        self._build_export_root()

        self.tab_widget = QTabWidget()
        self.tab_widget.addTab(self._build_camera_track_tab(), "Camera Track")
        self.tab_widget.addTab(self._build_matchmove_tab(), "Matchmove")
        self.tab_widget.addTab(self._build_face_track_tab(), "Face Track")
        self.tab_widget.addTab(self._build_playblast_tab(), "Playblast Settings")
        self.tab_widget.currentChanged.connect(self._on_tab_changed)
        self._content_layout.addWidget(self.tab_widget)

        self._build_frame_range()
        self._build_export_button()
        self._build_progress()
        self._build_log()

        # Version label
        ver_label = QLabel(TOOL_VERSION)
        ver_label.setAlignment(Qt.AlignRight)
        ver_label.setStyleSheet(
            "font-style: italic; font-size: {};".format(_scaled_px(10)))
        self._content_layout.addWidget(ver_label)

        scroll.setWidget(content)
        main_layout.addWidget(scroll)

    def _build_support_row(self):
        row = QHBoxLayout()
        ver_label = QLabel("{} {}".format(TOOL_NAME, TOOL_VERSION))
        ver_label.setStyleSheet(
            "color: #888888; font-size: {}; font-weight: bold;".format(
                _scaled_px(15)))
        row.addWidget(ver_label)
        row.addStretch()
        row.addWidget(QLabel("For Support - "))
        link = QPushButton("Shannon")
        link.setStyleSheet(
            "font-weight: bold; border: none; color: #5dade2; padding: 0;")
        link.setCursor(Qt.PointingHandCursor)
        link.setFlat(True)
        link.clicked.connect(lambda: __import__("webbrowser").open(
            "mailto:sgold1@pdoexperts.fb.com"
            "?subject=Export Genie {}".format(TOOL_VERSION)))
        link.setToolTip("sgold1@pdoexperts.fb.com")
        row.addWidget(link)
        self._content_layout.addLayout(row)

    def _build_scene_info(self):
        group = CollapsibleGroupBox("Scene Info")
        layout = QVBoxLayout()
        layout.setSpacing(4)
        self.scene_info_label = QLabel("Scene: (none)")
        layout.addWidget(self.scene_info_label)
        group.setLayout(layout)
        self._content_layout.addWidget(group)

    def _build_export_root(self):
        group = CollapsibleGroupBox("Export Directory")
        layout = QVBoxLayout()
        layout.setSpacing(6)

        path_row = QHBoxLayout()
        path_row.setSpacing(6)
        lbl = QLabel("Path:")
        lbl.setFixedWidth(40)
        path_row.addWidget(lbl)
        self.export_root_field = QLineEdit()
        self.export_root_field.setToolTip(
            "Root directory for all exported files")
        path_row.addWidget(self.export_root_field, 2)
        browse_btn = QPushButton("Browse...")
        browse_btn.setFixedWidth(85)
        browse_btn.clicked.connect(self._browse_export_root)
        path_row.addWidget(browse_btn)
        layout.addLayout(path_row)

        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        nlbl = QLabel("Export Folder:")
        nlbl.setFixedWidth(80)
        name_row.addWidget(nlbl)
        self.export_name_field = QLineEdit()
        self.export_name_field.setToolTip(
            "Shot folder under the export root: <shot>_<plate>_prePro3d, "
            "built from the scene file name. Each product's files carry "
            "the scene's version (e.g. _cam_v04).")
        self.export_name_field.setReadOnly(True)
        name_row.addWidget(self.export_name_field, 2)
        layout.addLayout(name_row)

        group.setLayout(layout)
        self._content_layout.addWidget(group)

    def _build_camera_track_tab(self):
        tab = QWidget()
        tab_layout = QVBoxLayout(tab)
        tab_layout.setSpacing(6)

        # Node Picker
        picker = CollapsibleGroupBox("Node Picker  (In the outliner)")
        picker_layout = QVBoxLayout()
        picker_layout.setSpacing(6)

        # Dynamic camera fields
        self.ct_camera_layout = QVBoxLayout()
        self.ct_camera_layout.setSpacing(6)
        picker_layout.addLayout(self.ct_camera_layout)

        # +/- buttons created here, injected into first row below
        self.ct_cam_plus_btn = QPushButton("+")
        self.ct_cam_plus_btn.setFixedWidth(26)
        self.ct_cam_plus_btn.setToolTip("Add another camera")
        self.ct_cam_plus_btn.clicked.connect(self._add_ct_camera_field)
        self.ct_cam_minus_btn = QPushButton("-")
        self.ct_cam_minus_btn.setFixedWidth(26)
        self.ct_cam_minus_btn.setVisible(False)
        self.ct_cam_minus_btn.setToolTip("Remove the last camera")
        self.ct_cam_minus_btn.clicked.connect(self._remove_ct_camera_field)

        # Separator between cameras and geo
        cam_geo_sep = QFrame()
        cam_geo_sep.setFrameShape(QFrame.HLine)
        cam_geo_sep.setStyleSheet("color: #555;")
        picker_layout.addWidget(cam_geo_sep)

        # Dynamic geo fields container
        self.ct_geo_layout = QVBoxLayout()
        self.ct_geo_layout.setSpacing(6)
        picker_layout.addLayout(self.ct_geo_layout)

        self.ct_geo_plus_btn = QPushButton("+")
        self.ct_geo_plus_btn.setFixedWidth(26)
        self.ct_geo_plus_btn.setToolTip("Add another geo group")
        self.ct_geo_plus_btn.clicked.connect(self._add_ct_geo_field)
        self.ct_minus_btn = QPushButton("-")
        self.ct_minus_btn.setFixedWidth(26)
        self.ct_minus_btn.setVisible(False)
        self.ct_minus_btn.setToolTip("Remove the last geo group")
        self.ct_minus_btn.clicked.connect(self._remove_ct_geo_field)

        # Separator between geo and object tracks
        geo_obj_sep = QFrame()
        geo_obj_sep.setFrameShape(QFrame.HLine)
        geo_obj_sep.setStyleSheet("color: #555;")
        picker_layout.addWidget(geo_obj_sep)

        # Dynamic object track fields
        self.ct_obj_track_layout = QVBoxLayout()
        self.ct_obj_track_layout.setSpacing(6)
        picker_layout.addLayout(self.ct_obj_track_layout)

        self.ct_obj_track_plus_btn = QPushButton("+")
        self.ct_obj_track_plus_btn.setFixedWidth(26)
        self.ct_obj_track_plus_btn.setToolTip("Add another object track")
        self.ct_obj_track_plus_btn.clicked.connect(
            self._add_ct_obj_track_field)
        self.ct_obj_track_minus_btn = QPushButton("-")
        self.ct_obj_track_minus_btn.setFixedWidth(26)
        self.ct_obj_track_minus_btn.setVisible(False)
        self.ct_obj_track_minus_btn.setToolTip(
            "Remove the last object track")
        self.ct_obj_track_minus_btn.clicked.connect(
            self._remove_ct_obj_track_field)

        picker.setLayout(picker_layout)
        tab_layout.addWidget(picker)

        # Add first camera, geo, and object track fields
        # then inject +/- buttons into each first row
        self._add_ct_camera_field()
        fr = self.ct_camera_entries[0]["widget"].layout().itemAt(1).layout()
        idx = fr.count() - 1
        fr.insertSpacing(idx, 12)
        fr.insertWidget(idx + 1, self.ct_cam_plus_btn)
        fr.insertWidget(idx + 2, self.ct_cam_minus_btn)

        self._add_ct_geo_field()
        fr = self.ct_geo_fields[0]["widget"].layout().itemAt(1).layout()
        idx = fr.count() - 1
        fr.insertSpacing(idx, 12)
        fr.insertWidget(idx + 1, self.ct_geo_plus_btn)
        fr.insertWidget(idx + 2, self.ct_minus_btn)

        self._add_ct_obj_track_field()
        fr = self.ct_obj_track_entries[0]["widget"].layout().itemAt(1).layout()
        idx = fr.count() - 1
        fr.insertSpacing(idx, 12)
        fr.insertWidget(idx + 1, self.ct_obj_track_plus_btn)
        fr.insertWidget(idx + 2, self.ct_obj_track_minus_btn)

        # Lens Distortion STMaps (for AE Grid Warp)
        stmap_group = CollapsibleGroupBox(
            "Lens Distortion STMaps  (for AE Grid Warp)")
        stmap_layout = QVBoxLayout()
        stmap_layout.setSpacing(6)

        # Which tracker wrote the STMaps. 3DE keeps the plate size as
        # the map's format and puts the overscan in the bounding box,
        # so the generated .nk must Reformat UD-res images to plate
        # res before redistorting; SynthEyes maps cover the whole
        # padded image and need no Reformat. Exactly one is required
        # whenever an STMap is assigned (see _validate_camera_track).
        src_row = QHBoxLayout()
        src_row.setSpacing(12)
        src_row.addWidget(QLabel("<b>STMaps exported from:</b>"))
        self.ct_stmap_sy_checkbox = QCheckBox("SynthEyes")
        self.ct_stmap_3de_checkbox = QCheckBox("3DEqualizer")
        for cb, other in (
                (self.ct_stmap_sy_checkbox, self.ct_stmap_3de_checkbox),
                (self.ct_stmap_3de_checkbox, self.ct_stmap_sy_checkbox)):
            cb.setToolTip(
                "Required when an STMap is assigned. Choose the "
                "application that exported the STMaps.")
            cb.toggled.connect(
                partial(lambda o, on: on and o.setChecked(False), other))
            src_row.addWidget(cb)
        src_row.addStretch(1)
        stmap_layout.addLayout(src_row)

        ud_lbl = QLabel("Undistort STMap (.exr):")
        stmap_layout.addWidget(ud_lbl)
        ud_row = QHBoxLayout()
        ud_row.setSpacing(6)
        self.ct_stmap_undistort_field = QLineEdit()
        self.ct_stmap_undistort_field.setReadOnly(True)
        self.ct_stmap_undistort_field.setToolTip(
            "32-bit EXR STMap for removing lens distortion")
        ud_row.addWidget(self.ct_stmap_undistort_field, 2)
        ud_btn = QPushButton("Browse...")
        ud_btn.setFixedWidth(85)
        ud_btn.clicked.connect(
            partial(self._browse_stmap, self.ct_stmap_undistort_field))
        ud_row.addWidget(ud_btn)
        stmap_layout.addLayout(ud_row)

        rd_lbl = QLabel("Redistort STMap (.exr):")
        stmap_layout.addWidget(rd_lbl)
        rd_row = QHBoxLayout()
        rd_row.setSpacing(6)
        self.ct_stmap_redistort_field = QLineEdit()
        self.ct_stmap_redistort_field.setReadOnly(True)
        self.ct_stmap_redistort_field.setToolTip(
            "32-bit EXR STMap for re-applying lens distortion")
        rd_row.addWidget(self.ct_stmap_redistort_field, 2)
        rd_btn = QPushButton("Browse...")
        rd_btn.setFixedWidth(85)
        rd_btn.clicked.connect(
            partial(self._browse_stmap, self.ct_stmap_redistort_field))
        rd_row.addWidget(rd_btn)
        stmap_layout.addLayout(rd_row)

        rp_lbl = QLabel("Raw Plate (distorted sequence):")
        stmap_layout.addWidget(rp_lbl)
        rp_row = QHBoxLayout()
        rp_row.setSpacing(6)
        self.ct_raw_plate_field = QLineEdit()
        self.ct_raw_plate_field.setReadOnly(True)
        self.ct_raw_plate_field.setToolTip(
            "First frame of the raw (distorted) plate sequence "
            "for the outer AE comp")
        rp_row.addWidget(self.ct_raw_plate_field, 2)
        rp_btn = QPushButton("Browse...")
        rp_btn.setFixedWidth(85)
        rp_btn.clicked.connect(
            partial(self._browse_plate, self.ct_raw_plate_field))
        rp_row.addWidget(rp_btn)
        stmap_layout.addLayout(rp_row)

        stmap_group.setLayout(stmap_layout)
        stmap_group.setChecked(True)           # expanded by default
        tab_layout.addWidget(stmap_group)

        # Export Formats
        formats = CollapsibleGroupBox("Export Formats")
        fmt_layout = QVBoxLayout()
        fmt_layout.setSpacing(4)
        self.ct_ma_checkbox = QCheckBox("  Maya ASCII (.ma)")
        self.ct_ma_checkbox.setChecked(True)
        self.ct_jsx_checkbox = QCheckBox("  After Effects (.jsx + .obj)")
        self.ct_jsx_checkbox.setChecked(True)
        self.ct_fbx_checkbox = QCheckBox("  FBX (.fbx)")
        self.ct_fbx_checkbox.setChecked(True)
        self.ct_abc_checkbox = QCheckBox("  Alembic (.abc)")
        self.ct_abc_checkbox.setChecked(True)
        self.ct_usd_checkbox = QCheckBox("  USD (.usd)")
        self.ct_usd_checkbox.setChecked(True)

        self.ct_mov_checkbox = QCheckBox("  Playblast QC (.mp4)")
        self.ct_mov_checkbox.setChecked(True)
        self.ct_array_checkbox = QCheckBox("  Array Cam")
        self.ct_array_checkbox.setChecked(True)
        self.ct_array_checkbox.setToolTip(
            "Second playblast through the camera with a 10x10x10 lattice of "
            "bipyramids locked in world space just in front of it, so "
            "extra camera movement is obvious (_array.mp4)")
        self.ct_nk_checkbox = QCheckBox("  Nuke script (.nk)")
        self.ct_nk_checkbox.setChecked(True)

        fmt_layout.addWidget(self.ct_ma_checkbox)
        fmt_layout.addWidget(self.ct_jsx_checkbox)
        fmt_layout.addWidget(self.ct_fbx_checkbox)
        fmt_layout.addWidget(self.ct_abc_checkbox)
        fmt_layout.addWidget(self.ct_usd_checkbox)
        fmt_layout.addWidget(self.ct_mov_checkbox)
        fmt_layout.addWidget(self.ct_array_checkbox)
        fmt_layout.addWidget(self.ct_nk_checkbox)
        formats.setLayout(fmt_layout)
        tab_layout.addWidget(formats)

        # Sky dome
        sep_sd = QFrame()
        sep_sd.setFrameShape(QFrame.HLine)
        sep_sd.setStyleSheet("color: #555;")
        tab_layout.addWidget(sep_sd)

        self.ct_skydome_checkbox = QCheckBox("  Include Skydome")
        self.ct_skydome_checkbox.setChecked(True)
        self.ct_skydome_checkbox.setToolTip(SKYDOME_CHECKBOX_TOOLTIP)
        tab_layout.addWidget(self.ct_skydome_checkbox)

        sep_p, preview_btn = self._build_preview_button_row()
        tab_layout.addWidget(sep_p)
        tab_layout.addWidget(preview_btn)
        tab_layout.addStretch()
        return tab

    def _build_matchmove_tab(self):
        tab = QWidget()
        tab_layout = QVBoxLayout(tab)
        tab_layout.setSpacing(6)

        # Node Picker
        picker = CollapsibleGroupBox("Node Picker  (In the outliner)")
        picker_layout = QVBoxLayout()
        picker_layout.setSpacing(6)

        # Dynamic camera fields
        self.mm_camera_layout = QVBoxLayout()
        self.mm_camera_layout.setSpacing(6)
        picker_layout.addLayout(self.mm_camera_layout)

        self.mm_cam_plus_btn = QPushButton("+")
        self.mm_cam_plus_btn.setFixedWidth(26)
        self.mm_cam_plus_btn.setToolTip("Add another camera")
        self.mm_cam_plus_btn.clicked.connect(self._add_mm_camera_field)
        self.mm_cam_minus_btn = QPushButton("-")
        self.mm_cam_minus_btn.setFixedWidth(26)
        self.mm_cam_minus_btn.setVisible(False)
        self.mm_cam_minus_btn.setToolTip("Remove the last camera")
        self.mm_cam_minus_btn.clicked.connect(self._remove_mm_camera_field)

        # Dynamic static geo fields
        self.mm_static_geo_layout = QVBoxLayout()
        self.mm_static_geo_layout.setSpacing(6)
        picker_layout.addLayout(self.mm_static_geo_layout)

        self.mm_static_plus_btn = QPushButton("+")
        self.mm_static_plus_btn.setFixedWidth(26)
        self.mm_static_plus_btn.setToolTip("Add another static geo group")
        self.mm_static_plus_btn.clicked.connect(self._add_mm_static_geo_field)
        self.mm_static_minus_btn = QPushButton("-")
        self.mm_static_minus_btn.setFixedWidth(26)
        self.mm_static_minus_btn.setVisible(False)
        self.mm_static_minus_btn.setToolTip("Remove the last static geo group")
        self.mm_static_minus_btn.clicked.connect(
            self._remove_mm_static_geo_field)

        # Add first camera, then inject +/- into its row
        self._add_mm_camera_field()
        fr = self.mm_camera_entries[0]["widget"].layout().itemAt(1).layout()
        idx = fr.count() - 1
        fr.insertSpacing(idx, 12)
        fr.insertWidget(idx + 1, self.mm_cam_plus_btn)
        fr.insertWidget(idx + 2, self.mm_cam_minus_btn)

        # Add first static geo field, then inject +/- into its row
        self._add_mm_static_geo_field()
        fr = self.mm_static_geo_fields[0]["widget"].layout().itemAt(1).layout()
        idx = fr.count() - 1
        fr.insertSpacing(idx, 12)
        fr.insertWidget(idx + 1, self.mm_static_plus_btn)
        fr.insertWidget(idx + 2, self.mm_static_minus_btn)

        # Separator
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color: #555;")
        picker_layout.addWidget(sep)

        # Dynamic rig/geo pairs
        self.mm_rig_geo_layout = QVBoxLayout()
        self.mm_rig_geo_layout.setSpacing(6)
        picker_layout.addLayout(self.mm_rig_geo_layout)

        self.mm_rg_plus_btn = QPushButton("+")
        self.mm_rg_plus_btn.setFixedWidth(26)
        self.mm_rg_plus_btn.setToolTip("Add another rig/geo pair")
        self.mm_rg_plus_btn.clicked.connect(self._add_rig_geo_pair)
        self.mm_minus_btn = QPushButton("-")
        self.mm_minus_btn.setFixedWidth(26)
        self.mm_minus_btn.setVisible(False)
        self.mm_minus_btn.setToolTip("Remove the last rig/geo pair")
        self.mm_minus_btn.clicked.connect(self._remove_rig_geo_pair)

        # Add first pair, then inject +/- into its rig row
        self._add_rig_geo_pair()
        first_pair_widget = self.mm_rig_geo_pairs[0]["widget"]
        # VBox: [0]=rig label, [1]=rig field row, [2]=geo label, [3]=geo row
        rig_hlayout = first_pair_widget.layout().itemAt(1).layout()
        idx = rig_hlayout.count() - 1
        rig_hlayout.insertSpacing(idx, 12)
        rig_hlayout.insertWidget(idx + 1, self.mm_rg_plus_btn)
        rig_hlayout.insertWidget(idx + 2, self.mm_minus_btn)

        picker.setLayout(picker_layout)
        tab_layout.addWidget(picker)

        # Export Formats
        formats = CollapsibleGroupBox("Export Formats")
        fmt_layout = QVBoxLayout()
        fmt_layout.setSpacing(4)
        self.mm_ma_checkbox = QCheckBox("  Maya ASCII (.ma)")
        self.mm_ma_checkbox.setChecked(True)
        self.mm_fbx_checkbox = QCheckBox("  FBX (.fbx)")
        self.mm_fbx_checkbox.setChecked(True)
        self.mm_abc_checkbox = QCheckBox("  Alembic (.abc)")
        self.mm_abc_checkbox.setChecked(True)
        # USD export temporarily disabled for matchmove pending further
        # testing of the GenHuman rig body-morph issue. Checkbox removed
        # from the UI; mm_usd_checkbox stays None and do_usd is forced
        # False in the matchmove paths.

        self.mm_mov_checkbox = QCheckBox("  Playblast QC (.mp4)")
        self.mm_mov_checkbox.setChecked(True)

        fmt_layout.addWidget(self.mm_ma_checkbox)
        fmt_layout.addWidget(self.mm_fbx_checkbox)
        fmt_layout.addWidget(self.mm_abc_checkbox)
        fmt_layout.addWidget(self.mm_mov_checkbox)
        formats.setLayout(fmt_layout)
        tab_layout.addWidget(formats)

        # T-pose
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.HLine)
        sep2.setStyleSheet("color: #555;")
        tab_layout.addWidget(sep2)

        tpose_row = QHBoxLayout()
        tpose_row.setSpacing(8)
        self.tpose_checkbox = QCheckBox("  Include T Pose")
        self.tpose_checkbox.setChecked(True)
        self.tpose_checkbox.setToolTip(
            "Include a T-pose frame before the animation start")
        tpose_row.addWidget(self.tpose_checkbox)
        self.tpose_frame_spin = QSpinBox()
        self.tpose_frame_spin.setRange(-99999, 99999)
        self.tpose_frame_spin.setValue(991)
        self.tpose_frame_spin.setFixedWidth(55)
        self.tpose_frame_spin.setToolTip("Frame number for the T-pose")
        tpose_row.addWidget(self.tpose_frame_spin)
        tpose_row.addStretch()
        tab_layout.addLayout(tpose_row)

        sep_p, preview_btn = self._build_preview_button_row()
        tab_layout.addWidget(sep_p)
        tab_layout.addWidget(preview_btn)
        tab_layout.addStretch()
        return tab

    def _build_face_track_tab(self):
        tab = QWidget()
        tab_layout = QVBoxLayout(tab)
        tab_layout.setSpacing(6)

        # Node Picker
        picker = CollapsibleGroupBox("Node Picker  (In the outliner)")
        picker_layout = QVBoxLayout()
        picker_layout.setSpacing(6)

        # Dynamic camera fields
        self.ft_camera_layout = QVBoxLayout()
        self.ft_camera_layout.setSpacing(6)
        picker_layout.addLayout(self.ft_camera_layout)

        self.ft_cam_plus_btn = QPushButton("+")
        self.ft_cam_plus_btn.setFixedWidth(26)
        self.ft_cam_plus_btn.setToolTip("Add another camera")
        self.ft_cam_plus_btn.clicked.connect(self._add_ft_camera_field)
        self.ft_cam_minus_btn = QPushButton("-")
        self.ft_cam_minus_btn.setFixedWidth(26)
        self.ft_cam_minus_btn.setVisible(False)
        self.ft_cam_minus_btn.setToolTip("Remove the last camera")
        self.ft_cam_minus_btn.clicked.connect(self._remove_ft_camera_field)

        # Dynamic static geo fields
        self.ft_static_geo_layout = QVBoxLayout()
        self.ft_static_geo_layout.setSpacing(6)
        picker_layout.addLayout(self.ft_static_geo_layout)

        self.ft_sg_plus_btn = QPushButton("+")
        self.ft_sg_plus_btn.setFixedWidth(26)
        self.ft_sg_plus_btn.setToolTip("Add another static geo group")
        self.ft_sg_plus_btn.clicked.connect(self._add_ft_static_geo_field)
        self.ft_sg_minus_btn = QPushButton("-")
        self.ft_sg_minus_btn.setFixedWidth(26)
        self.ft_sg_minus_btn.setVisible(False)
        self.ft_sg_minus_btn.setToolTip("Remove the last static geo group")
        self.ft_sg_minus_btn.clicked.connect(
            self._remove_ft_static_geo_field)

        # Separator
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color: #555;")
        picker_layout.addWidget(sep)

        # Dynamic face mesh entries
        self.ft_face_mesh_layout = QVBoxLayout()
        self.ft_face_mesh_layout.setSpacing(6)
        picker_layout.addLayout(self.ft_face_mesh_layout)

        self.ft_plus_btn = QPushButton("+")
        self.ft_plus_btn.setFixedWidth(26)
        self.ft_plus_btn.setToolTip("Add another face mesh entry")
        self.ft_plus_btn.clicked.connect(self._add_face_mesh_entry)
        self.ft_minus_btn = QPushButton("-")
        self.ft_minus_btn.setFixedWidth(26)
        self.ft_minus_btn.setVisible(False)
        self.ft_minus_btn.setToolTip("Remove the last face mesh entry")
        self.ft_minus_btn.clicked.connect(self._remove_face_mesh_entry)

        # Add first camera, static geo, and face mesh entries
        self._add_ft_camera_field()
        fr = self.ft_camera_entries[0]["widget"].layout().itemAt(1).layout()
        idx = fr.count() - 1
        fr.insertSpacing(idx, 12)
        fr.insertWidget(idx + 1, self.ft_cam_plus_btn)
        fr.insertWidget(idx + 2, self.ft_cam_minus_btn)

        self._add_ft_static_geo_field()
        fr = self.ft_static_geo_entries[0]["widget"].layout().itemAt(1).layout()
        idx = fr.count() - 1
        fr.insertSpacing(idx, 12)
        fr.insertWidget(idx + 1, self.ft_sg_plus_btn)
        fr.insertWidget(idx + 2, self.ft_sg_minus_btn)

        self._add_face_mesh_entry()
        fr = self.ft_face_mesh_entries[0]["widget"].layout().itemAt(1).layout()
        idx = fr.count() - 1
        fr.insertSpacing(idx, 12)
        fr.insertWidget(idx + 1, self.ft_plus_btn)
        fr.insertWidget(idx + 2, self.ft_minus_btn)

        picker.setLayout(picker_layout)
        tab_layout.addWidget(picker)

        # Export Formats
        formats = CollapsibleGroupBox("Export Formats")
        fmt_layout = QVBoxLayout()
        fmt_layout.setSpacing(4)
        self.ft_ma_checkbox = QCheckBox("  Maya ASCII (.ma)")
        self.ft_ma_checkbox.setChecked(True)
        self.ft_fbx_checkbox = QCheckBox("  FBX (.fbx)")
        self.ft_fbx_checkbox.setChecked(True)
        self.ft_abc_checkbox = QCheckBox("  Alembic (.abc)")
        self.ft_abc_checkbox.setChecked(True)
        self.ft_abc_checkbox.setToolTip(
            "Head track plus the whole set, cached as one Alembic.\n\n"
            "Unlike MA / FBX / USD this needs no blendshape conversion:\n"
            "AbcExport samples the mesh each frame, so an Alembic-driven\n"
            "head is re-cached as it stands.\n\n"
            "Every Static Geo entry is included, so use the + button to\n"
            "add set geo from the imported cache, from your own build, or\n"
            "from a prior camera-track task.")
        self.ft_usd_checkbox = QCheckBox("  USD (.usd)")
        self.ft_usd_checkbox.setChecked(True)

        self.ft_mov_checkbox = QCheckBox("  Playblast QC (.mp4)")
        self.ft_mov_checkbox.setChecked(True)

        fmt_layout.addWidget(self.ft_ma_checkbox)
        fmt_layout.addWidget(self.ft_fbx_checkbox)
        fmt_layout.addWidget(self.ft_abc_checkbox)
        fmt_layout.addWidget(self.ft_usd_checkbox)
        fmt_layout.addWidget(self.ft_mov_checkbox)
        formats.setLayout(fmt_layout)
        tab_layout.addWidget(formats)

        sep_p, preview_btn = self._build_preview_button_row()
        tab_layout.addWidget(sep_p)
        tab_layout.addWidget(preview_btn)
        tab_layout.addStretch()
        return tab

    def _on_username_edited(self):
        """Persist the username field's value to ``username.txt``."""
        name = self.pb_username_edit.text().strip()
        Exporter._set_username(name)
        # Normalize the field to the saved (stripped) value.
        if name != self.pb_username_edit.text():
            self.pb_username_edit.setText(name)

    def _build_playblast_tab(self):
        tab = QWidget()
        tab_layout = QVBoxLayout(tab)
        tab_layout.setSpacing(6)

        # General
        gen = CollapsibleGroupBox("General")
        gen_layout = QVBoxLayout()
        gen_layout.setSpacing(4)
        self.pb_aa16_cb = QCheckBox("  Anti-Aliasing 16x (increased RAM)")
        self.pb_aa16_cb.setToolTip(
            "Sets VP2.0 MSAA to 16 samples instead of 8.")
        gen_layout.addWidget(self.pb_aa16_cb)

        # The camera far clip is auto-fit a few units beyond the farthest
        # object (geo, camera path and any sky dome), so there is no UI
        # value for it -- see _playblast_far_clip. The only control is
        # turning the tool's handling off altogether.
        self.pb_bypass_clip_cb = QCheckBox("  Bypass Clipping Plane Ctrl")
        self.pb_bypass_clip_cb.setToolTip(
            "Export Genie leaves the near and far clipping planes alone:\n"
            "your camera's values are used for the playblasts and written\n"
            "to every export, and the .ma does not lock them.\n\n"
            "The plate still sits behind the geo, but never past your far\n"
            "clip. Anything beyond your far clip is clipped, so geo, the\n"
            "sky dome or the Array Cam grid can disappear from the movies.")
        gen_layout.addWidget(self.pb_bypass_clip_cb)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.HLine)
        sep2.setStyleSheet("color: #555;")
        gen_layout.addWidget(sep2)

        self.pb_raw_playblast_cb = QCheckBox(
            "  Use Current Viewport Settings")
        self.pb_raw_playblast_cb.setToolTip(
            "Playblast uses your current VP2.0 settings without modifications")
        gen_layout.addWidget(self.pb_raw_playblast_cb)
        self.pb_custom_vt_cb = QCheckBox("  Use Custom View Transform")
        self.pb_custom_vt_cb.setToolTip(
            "When checked, the playblast uses your current view transform "
            "instead of forcing Raw (sRGB)")
        gen_layout.addWidget(self.pb_custom_vt_cb)
        self.pb_hud_overlay_cb = QCheckBox(
            "  Show Frame / Focal Length HUD")
        self.pb_hud_overlay_cb.setChecked(True)
        self.pb_hud_overlay_cb.setToolTip(
            "Burn frame number and focal length into the playblast")
        gen_layout.addWidget(self.pb_hud_overlay_cb)

        self.pb_auto_qc_cam_cb = QCheckBox("  Auto-Place QC Camera")
        self.pb_auto_qc_cam_cb.setChecked(True)
        self.pb_auto_qc_cam_cb.setToolTip(
            "Place the QC camera automatically: locked off, level, and\n"
            "90 degrees around from the tracked camera, pulled back far\n"
            "enough to hold the geo and the whole camera path.\n\n"
            "Uncheck to skip the automatic placement and shoot the QC\n"
            "movie through the scene's persp camera exactly as you have\n"
            "framed it. Everything else is unchanged -- measuring stick,\n"
            "ground plane, wireframe and burn-ins all still apply.")
        gen_layout.addWidget(self.pb_auto_qc_cam_cb)

        # Username -- burned in next to the shot name on every tab's
        # playblast. Persisted to username.txt beside the script and
        # read at render time.
        user_row = QHBoxLayout()
        user_row.setSpacing(8)
        user_row.addWidget(QLabel("Username:"))
        self.pb_username_edit = QLineEdit()
        self.pb_username_edit.setText(Exporter._get_username())
        self.pb_username_edit.setPlaceholderText(
            "e.g. your name or email -- shown next to the shot name")
        self.pb_username_edit.setToolTip(
            "Saved to username.txt and burned into the top-left of "
            "every playblast next to the shot name. Leave blank to "
            "show only the shot name.")
        self.pb_username_edit.editingFinished.connect(
            self._on_username_edited)
        user_row.addWidget(self.pb_username_edit)
        gen_layout.addLayout(user_row)

        gen.setLayout(gen_layout)
        tab_layout.addWidget(gen)

        # Camera Track
        ct = CollapsibleGroupBox("Camera Track")
        ct_layout = QVBoxLayout()
        ct_layout.setSpacing(4)
        self.pb_wireframe_shader_cb = QCheckBox(
            "  useBackground Shader + Wireframe")
        self.pb_wireframe_shader_cb.setChecked(True)
        self.pb_wireframe_shader_cb.setToolTip(
            "Applies a useBackground shader to all geo with "
            "wireframe-on-shaded for the playblast")
        ct_layout.addWidget(self.pb_wireframe_shader_cb)
        ct.setLayout(ct_layout)
        tab_layout.addWidget(ct)

        # Matchmove / Face Track
        mmft = CollapsibleGroupBox("Matchmove / Face Track")
        mmft_layout = QVBoxLayout()
        mmft_layout.setSpacing(4)
        self.pb_motion_blur_cb = QCheckBox("  Motion Blur")
        self.pb_motion_blur_cb.setChecked(True)
        self.pb_motion_blur_cb.setToolTip(
            "Enable VP2.0 motion blur during playblast")
        mmft_layout.addWidget(self.pb_motion_blur_cb)

        self.pb_wireframe_overlay_cb = QCheckBox(
            "  Wireframe Overlay (MM + Face Track only)")
        self.pb_wireframe_overlay_cb.setChecked(True)
        self.pb_wireframe_overlay_cb.setToolTip(
            "Composite the character mesh as a front-facing wireframe\n"
            "on top of the Matchmove / Face Track QC render. Uses a\n"
            "useBackground shader so back faces are occluded — only\n"
            "front-facing wireframe edges are shown. Not used for the\n"
            "Camera Track output.")
        mmft_layout.addWidget(self.pb_wireframe_overlay_cb)

        # Wireframe overlay opacity slider (effective on dark areas).
        wf_op_row = QHBoxLayout()
        wf_op_row.setSpacing(8)
        wf_op_row.addWidget(QLabel("Wireframe Opacity:"))
        self.pb_wireframe_opacity_spin = QSpinBox()
        self.pb_wireframe_opacity_spin.setRange(10, 100)
        self.pb_wireframe_opacity_spin.setValue(50)
        self.pb_wireframe_opacity_spin.setSuffix("%")
        self.pb_wireframe_opacity_spin.setFixedWidth(80)
        self.pb_wireframe_opacity_spin.setToolTip(
            "Effective opacity of the wireframe edges over dark "
            "areas of the composite. Maya wireframes are dark "
            "(~20% luma) so the edges are boosted by "
            "<opacity>/20% before screen-blending.")
        wf_op_slider = QSlider(Qt.Horizontal)
        wf_op_slider.setRange(10, 100)
        wf_op_slider.setValue(50)
        self.pb_wireframe_opacity_spin.valueChanged.connect(
            wf_op_slider.setValue)
        wf_op_slider.valueChanged.connect(
            self.pb_wireframe_opacity_spin.setValue)
        wf_op_row.addWidget(self.pb_wireframe_opacity_spin)
        wf_op_row.addWidget(wf_op_slider)
        mmft_layout.addLayout(wf_op_row)

        # Wireframe overlay color on its own row so the opacity row
        # above stays narrow -- this row used to combine the opacity
        # slider, spin, and colour swatch, which pinned the docked
        # panel to a wide minimum.
        wf_clr_row = QHBoxLayout()
        wf_clr_row.setSpacing(8)
        wf_clr_row.addWidget(QLabel("Wireframe Color:"))
        self.pb_wireframe_color_btn = QPushButton()
        self.pb_wireframe_color_btn._color = (0.6, 0.1, 0.1)
        self._update_color_button(self.pb_wireframe_color_btn)
        self.pb_wireframe_color_btn.setFixedWidth(100)
        self.pb_wireframe_color_btn.setToolTip(
            "Color of the wireframe overlay")
        self.pb_wireframe_color_btn.clicked.connect(
            lambda: self._pick_color(self.pb_wireframe_color_btn))
        wf_clr_row.addWidget(self.pb_wireframe_color_btn)
        wf_clr_row.addStretch()
        mmft_layout.addLayout(wf_clr_row)

        mmft_layout.addWidget(QLabel("QC Checker Overlay"))

        # Color
        clr_row = QHBoxLayout()
        clr_row.setSpacing(8)
        clr_row.addWidget(QLabel("Color:"))
        self.pb_checker_color_btn = QPushButton()
        self.pb_checker_color_btn._color = (0.6, 0.1, 0.1)
        self._update_color_button(self.pb_checker_color_btn)
        self.pb_checker_color_btn.setFixedWidth(100)
        self.pb_checker_color_btn.setToolTip("Color of the UV checker overlay")
        self.pb_checker_color_btn.clicked.connect(
            lambda: self._pick_color(self.pb_checker_color_btn))
        clr_row.addWidget(self.pb_checker_color_btn)
        clr_row.addStretch()
        mmft_layout.addLayout(clr_row)

        # Scale slider
        sc_row = QHBoxLayout()
        sc_row.setSpacing(8)
        sc_row.addWidget(QLabel("Scale:"))
        self.pb_checker_scale_spin = QSpinBox()
        self.pb_checker_scale_spin.setRange(1, 32)
        self.pb_checker_scale_spin.setValue(15)
        self.pb_checker_scale_spin.setFixedWidth(70)
        self.pb_checker_scale_spin.setToolTip("Scale of the UV checker pattern")
        sc_slider = QSlider(Qt.Horizontal)
        sc_slider.setRange(1, 32)
        sc_slider.setValue(15)
        self.pb_checker_scale_spin.valueChanged.connect(sc_slider.setValue)
        sc_slider.valueChanged.connect(self.pb_checker_scale_spin.setValue)
        sc_row.addWidget(self.pb_checker_scale_spin)
        sc_row.addWidget(sc_slider)
        mmft_layout.addLayout(sc_row)

        # Opacity slider
        op_row = QHBoxLayout()
        op_row.setSpacing(8)
        op_row.addWidget(QLabel("Blend:"))
        self.pb_checker_opacity_spin = QSpinBox()
        self.pb_checker_opacity_spin.setRange(0, 100)
        self.pb_checker_opacity_spin.setValue(30)
        self.pb_checker_opacity_spin.setFixedWidth(70)
        self.pb_checker_opacity_spin.setToolTip(
            "Overlay blend opacity (0=plate only, 100=full mesh overlay)")
        op_slider = QSlider(Qt.Horizontal)
        op_slider.setRange(0, 100)
        op_slider.setValue(30)
        self.pb_checker_opacity_spin.valueChanged.connect(op_slider.setValue)
        op_slider.valueChanged.connect(self.pb_checker_opacity_spin.setValue)
        op_row.addWidget(self.pb_checker_opacity_spin)
        op_row.addWidget(op_slider)
        mmft_layout.addLayout(op_row)

        mmft.setLayout(mmft_layout)
        tab_layout.addWidget(mmft)

        # Presets -- save/restore every setting on this tab to a JSON
        # file stored beside the script (see _presets_dir).  Combo and
        # buttons are on separate rows so the group never forces the
        # docked window wider than its minimum width.
        presets = CollapsibleGroupBox("Presets")
        presets_layout = QVBoxLayout()
        presets_layout.setSpacing(4)
        combo_row = QHBoxLayout()
        combo_row.setSpacing(6)
        combo_row.addWidget(QLabel("Preset:"))
        self.preset_combo = QComboBox()
        self.preset_combo.setToolTip(
            "Saved Playblast Settings presets. Stored as .json files in "
            "the ExportGenie_presets folder beside the script.")
        combo_row.addWidget(self.preset_combo, 1)
        presets_layout.addLayout(combo_row)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        load_btn = QPushButton("Load")
        load_btn.setToolTip("Apply the selected preset to this tab")
        load_btn.clicked.connect(self._on_load_preset)
        btn_row.addWidget(load_btn)
        save_btn = QPushButton("Save As...")
        save_btn.setToolTip(
            "Save the current Playblast Settings as a new preset")
        save_btn.clicked.connect(self._on_save_preset)
        btn_row.addWidget(save_btn)
        del_btn = QPushButton("Delete")
        del_btn.setToolTip("Delete the selected preset file")
        del_btn.clicked.connect(self._on_delete_preset)
        btn_row.addWidget(del_btn)
        presets_layout.addLayout(btn_row)
        presets.setLayout(presets_layout)
        tab_layout.addWidget(presets)
        self._refresh_preset_combo()

        reset_row = QHBoxLayout()
        reset_row.addStretch()
        reset_btn = QPushButton("Reset to Defaults")
        reset_btn.setToolTip(
            "Restore all Playblast Settings on this tab to their defaults")
        reset_btn.clicked.connect(self._reset_playblast_defaults)
        reset_row.addWidget(reset_btn)
        tab_layout.addLayout(reset_row)

        tab_layout.addStretch()
        return tab

    def _reset_playblast_defaults(self):
        """Restore all Playblast Settings widgets to their build-time
        defaults."""
        if self._confirm_dialog(
                "Reset Playblast Settings",
                "Reset all Playblast Settings on this tab to their "
                "defaults?",
                buttons=["Reset", "Cancel"]) != "Reset":
            return
        self.pb_aa16_cb.setChecked(False)
        self.pb_raw_playblast_cb.setChecked(False)
        self.pb_custom_vt_cb.setChecked(False)
        self.pb_hud_overlay_cb.setChecked(True)
        self.pb_wireframe_shader_cb.setChecked(True)
        self.pb_motion_blur_cb.setChecked(True)
        self.pb_wireframe_overlay_cb.setChecked(True)
        self.pb_auto_qc_cam_cb.setChecked(True)
        self.pb_bypass_clip_cb.setChecked(False)
        self.pb_wireframe_opacity_spin.setValue(50)
        self.pb_wireframe_color_btn._color = (0.6, 0.1, 0.1)
        self._update_color_button(self.pb_wireframe_color_btn)
        self.pb_checker_color_btn._color = (0.6, 0.1, 0.1)
        self._update_color_button(self.pb_checker_color_btn)
        self.pb_checker_scale_spin.setValue(15)
        self.pb_checker_opacity_spin.setValue(30)

    # ------------------------------------------------------------------
    # Playblast Settings Presets
    # ------------------------------------------------------------------

    def _presets_dir(self, create=False):
        """Absolute path to the ``ExportGenie_presets`` folder beside
        this source file, mirroring where ``username.txt`` lives.

        Args:
            create: When True, create the folder if it is missing.

        Returns:
            str: The folder path, or None if it could not be created.
        """
        base = os.path.dirname(os.path.abspath(__file__))
        if os.path.basename(base) == "__pycache__":
            base = os.path.dirname(base)
        path = os.path.join(base, "ExportGenie_presets")
        if create and not os.path.isdir(path):
            try:
                os.makedirs(path)
            except OSError as exc:
                sys.stderr.write(
                    "Could not create presets folder: {}\n".format(exc))
                return None
        return path

    def _list_presets(self):
        """Sorted preset names (each is a ``.json`` filename sans
        extension) found in the presets folder."""
        folder = self._presets_dir()
        if not folder or not os.path.isdir(folder):
            return []
        return [os.path.splitext(f)[0] for f in sorted(os.listdir(folder))
                if f.lower().endswith(".json")]

    def _preset_path(self, name):
        """The existing preset file for *name* (its extension in any
        case, as _list_presets lists it), or None."""
        folder = self._presets_dir()
        if not folder or not os.path.isdir(folder):
            return None
        for f in os.listdir(folder):
            if (f.lower().endswith(".json")
                    and os.path.splitext(f)[0] == name):
                return os.path.join(folder, f)
        return None

    def _refresh_preset_combo(self, select=None):
        """Repopulate the preset combo from disk, optionally selecting
        ``select`` afterwards."""
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        names = self._list_presets()
        self.preset_combo.addItems(names)
        if select and select in names:
            self.preset_combo.setCurrentText(select)
        self.preset_combo.blockSignals(False)

    def _gather_playblast_preset(self):
        """Read every preset-tracked Playblast widget into a plain
        JSON-serializable dict keyed by attribute name."""
        data = {}
        for attr, kind in self._PLAYBLAST_PRESET_FIELDS:
            widget = getattr(self, attr)
            if kind == "check":
                data[attr] = widget.isChecked()
            elif kind == "spin":
                data[attr] = widget.value()
            elif kind == "color":
                data[attr] = list(widget._color)
        return data

    def _apply_playblast_preset(self, data):
        """Apply a settings dict (from ``_gather_playblast_preset``)
        back onto the widgets. Missing or malformed keys are skipped so
        the current value is left untouched."""
        for attr, kind in self._PLAYBLAST_PRESET_FIELDS:
            if attr not in data:
                continue
            widget = getattr(self, attr)
            value = data[attr]
            try:
                if kind == "check":
                    # Only a real JSON true/false: bool("false") is True.
                    if isinstance(value, bool):
                        widget.setChecked(value)
                elif kind == "spin":
                    widget.setValue(int(value))
                elif kind == "color":
                    rgb = tuple(float(c) for c in value)
                    if len(rgb) == 3 and all(0.0 <= c <= 1.0 for c in rgb):
                        widget._color = rgb
                        self._update_color_button(widget)
            except (TypeError, ValueError):
                continue

    def _on_save_preset(self):
        """Prompt for a name and write the current Playblast Settings to
        ``<name>.json`` in the presets folder."""
        name, ok = QInputDialog.getText(
            self, "Save Preset", "Preset name:")
        if not ok:
            return
        name = re.sub(r"[^A-Za-z0-9 _-]", "_", (name or "").strip())
        if not name:
            self._confirm_dialog(
                "Save Preset", "Please enter a valid preset name.")
            return
        folder = self._presets_dir(create=True)
        if not folder:
            self._confirm_dialog(
                "Save Preset", "Could not access the presets folder.")
            return
        path = os.path.join(folder, name + ".json")
        if os.path.isfile(path) and self._confirm_dialog(
                "Overwrite Preset",
                "A preset named '{}' already exists. Overwrite it?".format(
                    name),
                buttons=["Overwrite", "Cancel"]) != "Overwrite":
            return
        payload = {
            "tool": TOOL_NAME,
            "tool_version": TOOL_VERSION,
            "playblast_settings": self._gather_playblast_preset(),
        }
        try:
            with open(path, "w") as fh:
                json.dump(payload, fh, indent=2)
        except (IOError, OSError) as exc:
            self._confirm_dialog(
                "Save Preset", "Could not save preset:\n{}".format(exc))
            return
        self._refresh_preset_combo(select=name)
        self._log("Saved Playblast preset '{}'.".format(name))

    def _on_load_preset(self):
        """Apply the preset currently selected in the combo."""
        name = self.preset_combo.currentText().strip()
        if not name:
            self._confirm_dialog(
                "Load Preset", "No preset selected to load.")
            return
        path = self._preset_path(name)
        if not path:
            self._confirm_dialog(
                "Load Preset", "Preset '{}' was not found.".format(name))
            self._refresh_preset_combo()
            return
        try:
            with open(path, "r") as fh:
                payload = json.load(fh)
        except (IOError, OSError, ValueError) as exc:
            self._confirm_dialog(
                "Load Preset", "Could not read preset:\n{}".format(exc))
            return
        settings = payload.get("playblast_settings") if isinstance(
            payload, dict) else None
        if not isinstance(settings, dict):
            self._confirm_dialog(
                "Load Preset",
                "Preset '{}' is not a valid Playblast preset.".format(name))
            return
        self._apply_playblast_preset(settings)
        self._log("Loaded Playblast preset '{}'.".format(name))

    def _on_delete_preset(self):
        """Delete the preset file selected in the combo (with confirm)."""
        name = self.preset_combo.currentText().strip()
        if not name:
            self._confirm_dialog(
                "Delete Preset", "No preset selected to delete.")
            return
        if self._confirm_dialog(
                "Delete Preset",
                "Delete preset '{}'? This cannot be undone.".format(name),
                buttons=["Delete", "Cancel"]) != "Delete":
            return
        path = self._preset_path(name)
        if not path:
            self._confirm_dialog(
                "Delete Preset", "Preset '{}' was not found.".format(name))
            self._refresh_preset_combo()
            return
        try:
            os.remove(path)
        except OSError as exc:
            self._confirm_dialog(
                "Delete Preset",
                "Could not delete preset:\n{}".format(exc))
            return
        self._refresh_preset_combo()
        self._log("Deleted Playblast preset '{}'.".format(name))

    def _build_frame_range(self):
        group = CollapsibleGroupBox("Frame Range")
        layout = QVBoxLayout()
        layout.setSpacing(6)

        fr_row = QHBoxLayout()
        fr_row.setSpacing(6)
        fr_row.addWidget(QLabel("Start:"))
        spin_pad_ss = "QSpinBox::up-button, QSpinBox::down-button { left: 3px; }"
        self.start_frame_spin = QSpinBox()
        self.start_frame_spin.setRange(-999999, 999999)
        self.start_frame_spin.setValue(1001)
        self.start_frame_spin.setFixedWidth(68)
        self.start_frame_spin.setStyleSheet(spin_pad_ss)
        self.start_frame_spin.setToolTip("First frame of the export range")
        fr_row.addWidget(self.start_frame_spin)
        fr_row.addSpacing(24)
        fr_row.addWidget(QLabel("End:"))
        self.end_frame_spin = QSpinBox()
        self.end_frame_spin.setRange(-999999, 999999)
        self.end_frame_spin.setValue(1001)
        self.end_frame_spin.setFixedWidth(68)
        self.end_frame_spin.setStyleSheet(spin_pad_ss)
        self.end_frame_spin.setToolTip("Last frame of the export range")
        fr_row.addWidget(self.end_frame_spin)
        fr_row.addStretch()
        layout.addLayout(fr_row)

        tl_btn = QPushButton("Use Timeline Range")
        tl_btn.setToolTip("Set start/end frames from the scene timeline")
        tl_btn.clicked.connect(self._set_timeline_range)
        layout.addWidget(tl_btn)

        group.setLayout(layout)
        self._content_layout.addWidget(group)

    def _build_export_button(self):
        self._content_layout.addSpacing(8)
        export_btn = QPushButton("E X P O R T")
        export_btn.setObjectName("exportButton")
        export_btn.setFixedHeight(40)
        export_btn.setToolTip("Run the export for all checked formats")
        export_btn.clicked.connect(self._on_export)
        self._content_layout.addWidget(export_btn)
        self._content_layout.addSpacing(4)

    def _build_progress(self):
        prog_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximum(100)
        self.progress_bar.setFixedHeight(20)
        self.progress_bar.setVisible(False)
        prog_row.addWidget(self.progress_bar)
        self.progress_label = QLabel("")
        self.progress_label.setAlignment(Qt.AlignRight)
        self.progress_label.setStyleSheet(
            "font-size: {};".format(_scaled_px(10)))
        self.progress_label.setVisible(False)
        prog_row.addWidget(self.progress_label)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setToolTip(
            "Stop the export and put the scene back the way it was")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._on_cancel_export)
        prog_row.addWidget(self.cancel_btn)
        self._content_layout.addLayout(prog_row)

    def _build_log(self):
        group = CollapsibleGroupBox("Status")
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 2, 0, 0)
        self.log_field = QTextEdit()
        self.log_field.setObjectName("logField")
        self.log_field.setReadOnly(True)
        self.log_field.setFixedHeight(480)
        layout.addWidget(self.log_field)
        group.setLayout(layout)
        self._content_layout.addWidget(group)

    # ------------------------------------------------------------------
    # Dynamic Field Lists
    # ------------------------------------------------------------------

    def _add_ct_camera_field(self):
        idx = len(self.ct_camera_entries) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)
        lbl = QLabel("Camera{}:".format(suffix))
        row_layout.addWidget(lbl)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field = QLineEdit()
        field.setReadOnly(True)
        field.setToolTip("Select a camera to export")
        field_row.addWidget(field, 2)
        btn = QPushButton("<< Load Sel")
        btn.setFixedWidth(100)
        btn.clicked.connect(
            partial(self._load_selection_into, field, "camera"))
        field_row.addWidget(btn)
        row_layout.addLayout(field_row)

        self.ct_camera_layout.addWidget(row)
        self.ct_camera_entries.append({"widget": row, "field": field})
        if self.ct_cam_minus_btn:
            self.ct_cam_minus_btn.setVisible(
                len(self.ct_camera_entries) >= 2)

    def _remove_ct_camera_field(self):
        if len(self.ct_camera_entries) <= 1:
            return
        entry = self.ct_camera_entries.pop()
        entry["widget"].deleteLater()
        self.ct_cam_minus_btn.setVisible(
            len(self.ct_camera_entries) >= 2)

    def _add_ct_geo_field(self):
        idx = len(self.ct_geo_fields) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)
        lbl = QLabel("Geo Group{}:".format(suffix))
        row_layout.addWidget(lbl)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field = QLineEdit()
        field.setReadOnly(True)
        field.setToolTip("Select a top-level geo group to export")
        field_row.addWidget(field, 2)
        btn = QPushButton("<< Load Sel")
        btn.setFixedWidth(100)
        btn.clicked.connect(
            partial(self._load_selection_into, field, "geo"))
        field_row.addWidget(btn)
        row_layout.addLayout(field_row)

        self.ct_geo_layout.addWidget(row)
        self.ct_geo_fields.append({"widget": row, "field": field})
        if self.ct_minus_btn:
            self.ct_minus_btn.setVisible(len(self.ct_geo_fields) >= 2)

    def _remove_ct_geo_field(self):
        if len(self.ct_geo_fields) <= 1:
            return
        entry = self.ct_geo_fields.pop()
        entry["widget"].deleteLater()
        self.ct_minus_btn.setVisible(len(self.ct_geo_fields) >= 2)

    def _add_ct_obj_track_field(self):
        idx = len(self.ct_obj_track_entries) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)
        lbl = QLabel("Object Track{}:".format(suffix))
        row_layout.addWidget(lbl)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field = QLineEdit()
        field.setReadOnly(True)
        field.setToolTip("Select an object track to export")
        field_row.addWidget(field, 2)
        btn = QPushButton("<< Load Sel")
        btn.setFixedWidth(100)
        btn.clicked.connect(
            partial(self._load_selection_into, field, "geo"))
        field_row.addWidget(btn)
        row_layout.addLayout(field_row)

        self.ct_obj_track_layout.addWidget(row)
        self.ct_obj_track_entries.append({"widget": row, "field": field})
        if self.ct_obj_track_minus_btn:
            self.ct_obj_track_minus_btn.setVisible(
                len(self.ct_obj_track_entries) >= 2)

    def _remove_ct_obj_track_field(self):
        if len(self.ct_obj_track_entries) <= 1:
            return
        entry = self.ct_obj_track_entries.pop()
        entry["widget"].deleteLater()
        self.ct_obj_track_minus_btn.setVisible(
            len(self.ct_obj_track_entries) >= 2)

    def _add_mm_camera_field(self):
        idx = len(self.mm_camera_entries) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)
        lbl = QLabel("Camera{}:".format(suffix))
        row_layout.addWidget(lbl)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field = QLineEdit()
        field.setReadOnly(True)
        field.setToolTip("Select a camera to export")
        field_row.addWidget(field, 2)
        btn = QPushButton("<< Load Sel")
        btn.setFixedWidth(100)
        btn.clicked.connect(
            partial(self._load_selection_into, field, "camera"))
        field_row.addWidget(btn)
        row_layout.addLayout(field_row)

        self.mm_camera_layout.addWidget(row)
        self.mm_camera_entries.append({"widget": row, "field": field})
        if self.mm_cam_minus_btn:
            self.mm_cam_minus_btn.setVisible(
                len(self.mm_camera_entries) >= 2)

    def _remove_mm_camera_field(self):
        if len(self.mm_camera_entries) <= 1:
            return
        entry = self.mm_camera_entries.pop()
        entry["widget"].deleteLater()
        self.mm_cam_minus_btn.setVisible(
            len(self.mm_camera_entries) >= 2)

    def _add_mm_static_geo_field(self):
        idx = len(self.mm_static_geo_fields) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)
        lbl = QLabel("Static Geo{}:".format(suffix))
        row_layout.addWidget(lbl)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field = QLineEdit()
        field.setReadOnly(True)
        field.setToolTip("Select static/proxy geometry group")
        field_row.addWidget(field, 2)
        btn = QPushButton("<< Load Sel")
        btn.setFixedWidth(100)
        btn.clicked.connect(
            partial(self._load_selection_into, field, "proxy"))
        field_row.addWidget(btn)
        row_layout.addLayout(field_row)

        self.mm_static_geo_layout.addWidget(row)
        self.mm_static_geo_fields.append({"widget": row, "field": field})
        if self.mm_static_minus_btn:
            self.mm_static_minus_btn.setVisible(
                len(self.mm_static_geo_fields) >= 2)

    def _remove_mm_static_geo_field(self):
        if len(self.mm_static_geo_fields) <= 1:
            return
        entry = self.mm_static_geo_fields.pop()
        entry["widget"].deleteLater()
        self.mm_static_minus_btn.setVisible(
            len(self.mm_static_geo_fields) >= 2)

    def _add_rig_geo_pair(self):
        idx = len(self.mm_rig_geo_pairs) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)

        rlbl = QLabel("Main Rig Group{}:".format(suffix))
        row_layout.addWidget(rlbl)
        rig_row = QHBoxLayout()
        rig_row.setSpacing(6)
        rig_field = QLineEdit()
        rig_field.setReadOnly(True)
        rig_field.setToolTip("Select the control rig group")
        rig_row.addWidget(rig_field, 2)
        rig_btn = QPushButton("<< Load Sel")
        rig_btn.setFixedWidth(100)
        rig_btn.clicked.connect(
            partial(self._load_selection_into, rig_field, "rig"))
        rig_row.addWidget(rig_btn)
        row_layout.addLayout(rig_row)

        glbl = QLabel("Mesh Group{}:".format(suffix))
        row_layout.addWidget(glbl)
        geo_row = QHBoxLayout()
        geo_row.setSpacing(6)
        geo_field = QLineEdit()
        geo_field.setReadOnly(True)
        geo_field.setToolTip("Select the animated geo group")
        geo_row.addWidget(geo_field, 2)
        geo_btn = QPushButton("<< Load Sel")
        geo_btn.setFixedWidth(100)
        geo_btn.clicked.connect(
            partial(self._load_selection_into, geo_field, "geo"))
        geo_row.addWidget(geo_btn)
        row_layout.addLayout(geo_row)

        self.mm_rig_geo_layout.addWidget(row)
        self.mm_rig_geo_pairs.append({
            "rig_field": rig_field,
            "geo_field": geo_field,
            "widget": row,
        })
        if self.mm_minus_btn:
            self.mm_minus_btn.setVisible(len(self.mm_rig_geo_pairs) >= 2)

    def _remove_rig_geo_pair(self):
        if len(self.mm_rig_geo_pairs) <= 1:
            return
        entry = self.mm_rig_geo_pairs.pop()
        entry["widget"].deleteLater()
        self.mm_minus_btn.setVisible(len(self.mm_rig_geo_pairs) >= 2)

    def _add_ft_camera_field(self):
        idx = len(self.ft_camera_entries) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)
        lbl = QLabel("Camera{}:".format(suffix))
        row_layout.addWidget(lbl)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field = QLineEdit()
        field.setReadOnly(True)
        field.setToolTip("Select a camera to export")
        field_row.addWidget(field, 2)
        btn = QPushButton("<< Load Sel")
        btn.setFixedWidth(100)
        btn.clicked.connect(
            partial(self._load_selection_into, field, "camera"))
        field_row.addWidget(btn)
        row_layout.addLayout(field_row)

        self.ft_camera_layout.addWidget(row)
        self.ft_camera_entries.append({"widget": row, "field": field})
        if self.ft_cam_minus_btn:
            self.ft_cam_minus_btn.setVisible(
                len(self.ft_camera_entries) >= 2)

    def _remove_ft_camera_field(self):
        if len(self.ft_camera_entries) <= 1:
            return
        entry = self.ft_camera_entries.pop()
        entry["widget"].deleteLater()
        self.ft_cam_minus_btn.setVisible(
            len(self.ft_camera_entries) >= 2)

    def _add_ft_static_geo_field(self):
        idx = len(self.ft_static_geo_entries) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)
        lbl = QLabel("Static Geo{}:".format(suffix))
        row_layout.addWidget(lbl)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field = QLineEdit()
        field.setReadOnly(True)
        field.setToolTip("Select static geometry group")
        field_row.addWidget(field, 2)
        btn = QPushButton("<< Load Sel")
        btn.setFixedWidth(100)
        btn.clicked.connect(
            partial(self._load_selection_into, field, "proxy"))
        field_row.addWidget(btn)
        row_layout.addLayout(field_row)

        self.ft_static_geo_layout.addWidget(row)
        self.ft_static_geo_entries.append(
            {"widget": row, "field": field})
        if self.ft_sg_minus_btn:
            self.ft_sg_minus_btn.setVisible(
                len(self.ft_static_geo_entries) >= 2)

    def _remove_ft_static_geo_field(self):
        if len(self.ft_static_geo_entries) <= 1:
            return
        entry = self.ft_static_geo_entries.pop()
        entry["widget"].deleteLater()
        self.ft_sg_minus_btn.setVisible(
            len(self.ft_static_geo_entries) >= 2)

    def _add_face_mesh_entry(self):
        idx = len(self.ft_face_mesh_entries) + 1
        suffix = "" if idx == 1 else " {}".format(idx)

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(2)
        lbl = QLabel("Face Mesh{}:".format(suffix))
        row_layout.addWidget(lbl)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field = QLineEdit()
        field.setReadOnly(True)
        field.setToolTip("Select a face mesh to export")
        field_row.addWidget(field, 2)
        btn = QPushButton("<< Load Sel")
        btn.setFixedWidth(100)
        btn.clicked.connect(
            partial(self._load_selection_into, field, "geo"))
        field_row.addWidget(btn)
        row_layout.addLayout(field_row)

        self.ft_face_mesh_layout.addWidget(row)
        self.ft_face_mesh_entries.append({"widget": row, "field": field})
        if self.ft_minus_btn:
            self.ft_minus_btn.setVisible(len(self.ft_face_mesh_entries) >= 2)

    def _remove_face_mesh_entry(self):
        if len(self.ft_face_mesh_entries) <= 1:
            return
        entry = self.ft_face_mesh_entries.pop()
        entry["widget"].deleteLater()
        self.ft_minus_btn.setVisible(len(self.ft_face_mesh_entries) >= 2)

    # ------------------------------------------------------------------
    # Color Picker Helpers
    # ------------------------------------------------------------------

    def _pick_color(self, btn):
        r, g, b = btn._color
        color = QColorDialog.getColor(
            QColor(int(r * 255), int(g * 255), int(b * 255)), self)
        if color.isValid():
            btn._color = (color.redF(), color.greenF(), color.blueF())
            self._update_color_button(btn)

    def _update_color_button(self, btn):
        r, g, b = btn._color
        btn.setStyleSheet(
            "background-color: rgb({},{},{}); min-width: 60px; "
            "min-height: 20px; border: 1px solid #555; "
            "border-radius: 3px;".format(
                int(r * 255), int(g * 255), int(b * 255)))

    # ------------------------------------------------------------------
    # Confirm Dialog Helper
    # ------------------------------------------------------------------

    def _confirm_dialog(self, title, message, buttons=None):
        """Show a dialog. Returns the clicked button label string."""
        if buttons is None:
            buttons = ["OK"]
        msg = QMessageBox(self)
        msg.setWindowTitle(title)
        msg.setText(message)
        btn_objs = {}
        for i, label in enumerate(buttons):
            role = (QMessageBox.AcceptRole if i == 0
                    else QMessageBox.RejectRole)
            b = msg.addButton(label, role)
            btn_objs[label] = b
            if i == 0:
                msg.setDefaultButton(b)
        # Escape, the window's X, or no recorded click mean the last
        # (cancel) button, never the first: it is the one that acts.
        msg.setEscapeButton(btn_objs[buttons[-1]])
        msg.exec_()
        clicked = msg.clickedButton()
        for label, b in btn_objs.items():
            if b == clicked:
                return label
        return buttons[-1]

    def _require_username(self):
        """Gate a playblast on a saved username being present.

        Returns True when ``username.txt`` holds a name.  When it is
        missing, shows a friendly, bold reminder (deliberately not
        styled as an error  -- no warning/critical icon) and returns
        False so the caller can abort the playblast.
        """
        if Exporter._get_username():
            return True
        msg = QMessageBox(self)
        msg.setWindowTitle("Username Required")
        msg.setIcon(QMessageBox.NoIcon)
        msg.setTextFormat(Qt.RichText)
        msg.setText(
            "<div style='font-size:14px; font-weight:bold;'>"
            "Add your username in the Playblast Settings tab before "
            "creating a playblast.</div>"
            "<div style='margin-top:10px; font-weight:normal;'>"
            "Your username is burned into the top-left of every "
            "playblast so each shot can be traced back to you  -- "
            "it's required before a playblast can run.</div>"
        )
        ok = msg.addButton("Got it", QMessageBox.AcceptRole)
        msg.setDefaultButton(ok)
        msg.exec_()
        return False

    # ------------------------------------------------------------------
    # Tab Helpers
    # ------------------------------------------------------------------

    def _on_tab_changed(self, index):
        if index < 3:
            self._last_export_tab = [
                TAB_CAMERA_TRACK, TAB_MATCHMOVE, TAB_FACE_TRACK][index]

    def _get_active_tab(self):
        """Return the active export tab identifier, or None if the
        user is on the Playblast Settings tab (which has no export
        context of its own)."""
        idx = self.tab_widget.currentIndex()
        if idx == 0:
            self._last_export_tab = TAB_CAMERA_TRACK
            return TAB_CAMERA_TRACK
        elif idx == 1:
            self._last_export_tab = TAB_MATCHMOVE
            return TAB_MATCHMOVE
        elif idx == 2:
            self._last_export_tab = TAB_FACE_TRACK
            return TAB_FACE_TRACK
        return None

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------

    def _browse_export_root(self):
        result = QFileDialog.getExistingDirectory(
            self, "Select Export Root Directory")
        if result:
            self.export_root_field.setText(result)

    def _browse_plate(self, target_field):
        result = QFileDialog.getOpenFileName(
            self, "Select Plate (first frame)", "",
            "Image Files (*.exr *.dpx *.png *.jpg *.tif *.tiff)"
            ";;All Files (*)")
        if isinstance(result, (list, tuple)):
            result = result[0]
        if result:
            target_field.setText(result)

    def _browse_stmap(self, target_field):
        result = QFileDialog.getOpenFileName(
            self, "Select STMap EXR", "",
            "EXR Files (*.exr);;All Files (*)")
        if isinstance(result, (list, tuple)):
            result = result[0]
        if result:
            target_field.setText(result)

    def _load_selection_into(self, target_field, role):
        """Validate the current selection and load it into a QLineEdit."""
        if target_field.text().strip():
            target_field.setText("")
            return

        sel = cmds.ls(selection=True, long=False)
        if not sel:
            self._confirm_dialog(
                "No Selection",
                "Export Genie {}\n\nNothing is selected. "
                "Please select an object first.".format(TOOL_VERSION))
            return

        obj = sel[0]

        if role == "camera":
            # Exactly one node, and it must be the camera itself (its
            # transform or its shape) -- never a group above it, and
            # never a multi-selection that merely starts with it.
            shapes = cmds.listRelatives(
                obj, shapes=True, type="camera") or []
            if len(sel) == 1 and not shapes and \
                    cmds.nodeType(obj) == "camera":
                obj = (cmds.listRelatives(obj, parent=True)
                       or [obj])[0]
            elif len(sel) != 1 or not shapes:
                self._confirm_dialog(
                    "Bad Selection",
                    "Export Genie {}\n\nBad selection: {}.\n\n"
                    "Select only the camera itself (the camera "
                    "icon in the Outliner), not a group or other "
                    "node.".format(
                        TOOL_VERSION,
                        "'{}' is not a camera".format(obj)
                        if len(sel) == 1
                        else "{} nodes are selected".format(
                            len(sel))))
                return
        else:
            if cmds.nodeType(obj) != "transform":
                role_labels = {
                    "geo": "geo group/root",
                    "rig": "rig root",
                    "proxy": "static geo root",
                }
                self._confirm_dialog(
                    "Invalid Selection",
                    "Export Genie {}\n\n'{}' is not a transform node. "
                    "Please select the {}.".format(
                        TOOL_VERSION, obj,
                        role_labels.get(role, role)))
                return

        target_field.setText(obj)

        if role == "camera":
            self._set_frame_range_from_camera(obj)

    def _set_frame_range_from_camera(self, cam_xform):
        """Set start/end frames from the camera's animation curve extents."""
        keys = []
        # (node, is_ancestor). Full paths: a short parent name that is
        # not unique would fail or pick up some other node's keys.
        nodes_to_check = [(cam_xform, False)]
        shapes = cmds.listRelatives(
            cam_xform, shapes=True, type="camera", fullPath=True) or []
        nodes_to_check.extend((shp, False) for shp in shapes)
        node = cam_xform
        while True:
            parents = cmds.listRelatives(
                node, parent=True, fullPath=True)
            if not parents:
                break
            node = parents[0]
            nodes_to_check.append((node, True))

        for n, is_ancestor in nodes_to_check:
            # Only the extremes matter; findKeyframe returns two
            # scalars instead of marshalling every key time of a
            # baked track (a key per frame on ~10 curves).
            # Time curves only: a driven key's input is not a frame.
            anim_curves = cmds.ls(cmds.listConnections(
                n, source=True, destination=False,
                type="animCurve") or [], type=(
                    "animCurveTL", "animCurveTA",
                    "animCurveTU", "animCurveTT")) or []
            if is_ancestor:
                # A lone key on a parent group holds a pose; it is not
                # part of the shot's range.
                anim_curves = [
                    ac for ac in anim_curves
                    if (cmds.keyframe(
                        ac, query=True, keyframeCount=True) or 0) > 1]
            if not anim_curves:
                continue
            try:
                first = cmds.findKeyframe(anim_curves, which="first")
                last = cmds.findKeyframe(anim_curves, which="last")
                keys.extend([first, last])
            except Exception:
                for ac in anim_curves:
                    ac_keys = cmds.keyframe(
                        ac, query=True, timeChange=True) or []
                    keys.extend(ac_keys)

        if not keys:
            all_descendants = cmds.listRelatives(
                cam_xform, allDescendents=True,
                fullPath=True) or [cam_xform]
            all_descendants.append(cam_xform)
            # One batched query instead of one per descendant.
            conns = cmds.listConnections(
                all_descendants, source=True,
                type="AlembicNode") or []
            for abc_node in conns:
                try:
                    start_t = cmds.getAttr(
                        abc_node + ".startFrame")
                    end_t = cmds.getAttr(
                        abc_node + ".endFrame")
                    keys.extend([start_t, end_t])
                except Exception:
                    pass

        if keys:
            first_frame = int(min(keys))
            last_frame = int(max(keys))
            self.start_frame_spin.setValue(first_frame)
            self.end_frame_spin.setValue(last_frame)

    def _load_selection(self, tab_prefix, role):
        """Load the current viewport selection into the appropriate field."""
        if tab_prefix == "ct":
            first_cam = (self.ct_camera_entries[0]["field"]
                         if self.ct_camera_entries else None)
            field_map = {"camera": first_cam}
        elif tab_prefix == "ft":
            first_ft_cam = (self.ft_camera_entries[0]["field"]
                            if self.ft_camera_entries else None)
            first_ft_sg = (self.ft_static_geo_entries[0]["field"]
                           if self.ft_static_geo_entries else None)
            field_map = {
                "camera": first_ft_cam,
                "proxy": first_ft_sg,
            }
        else:
            first_mm_cam = (self.mm_camera_entries[0]["field"]
                            if self.mm_camera_entries else None)
            field_map = {"camera": first_mm_cam}

        target_field = field_map.get(role)
        if not target_field:
            return
        self._load_selection_into(target_field, role)

    def _set_timeline_range(self):
        start = cmds.playbackOptions(query=True, animationStartTime=True)
        end = cmds.playbackOptions(query=True, animationEndTime=True)
        self.start_frame_spin.setValue(int(start))
        self.end_frame_spin.setValue(int(end))

    def _on_tpose_toggled(self, checked):
        pass

    def _on_tpose_frame_changed(self, value):
        pass

    def _refresh_scene_info(self):
        # Guard against C++ widget already deleted (scriptJob can
        # fire after the workspace control is torn down).
        try:
            if not _shiboken_isValid(self):
                return
        except Exception:
            return
        scene_path = cmds.file(query=True, sceneName=True)
        if scene_path:
            scene_short = os.path.basename(scene_path)
            self.scene_info_label.setText("Scene: " + scene_short)
            _, _, folder_name = self._export_naming()
            self.export_name_field.setText(folder_name)
            self.export_root_field.setPlaceholderText(folder_name)
        else:
            self.scene_info_label.setText("Scene: (unsaved scene)")
            self.export_name_field.setText("")
            self.export_root_field.setPlaceholderText("")

    def _log(self, message):
        self.log_field.append(message)
        self.log_field.moveCursor(QTextCursor.End)

    def _log_result(self, label, success):
        """Append a single-line task result to the log.

        success=True  -> 'MA complete.'
        success=False -> 'MA failed. See Script Editor.'
        """
        if success:
            self._log("{} complete.".format(label))
        else:
            self._log("{} failed. See Script Editor.".format(label))

    def _auto_fit_camera_far(self, cameras, geo_nodes,
                             start_frame, end_frame):
        """Set each camera's far clip + image plane depth so the
        scene's farthest geo+1u sits inside the view volume.

        Samples [start, mid, end] frames so animated cameras and
        animated geo are both covered. Returns the largest far
        value applied across all cameras (for downstream playblast),
        or None if nothing was computed.
        """
        cams = [c for c in (cameras or [])
                if c and cmds.objExists(c)]
        if not cams or not geo_nodes:
            return None
        sf, ef = int(start_frame), int(end_frame)
        if ef < sf:
            sf, ef = ef, sf
        mid = sf + (ef - sf) // 2
        frames = sorted(set([sf, mid, ef]))
        max_far = 0.0
        # One shared measurement pass for all cameras -- the geo
        # bboxes are camera-independent.
        fars = Exporter.compute_far_distances(
            cams, geo_nodes, frames=frames, padding=1.0,
            log_fn=self._log)
        for cam in cams:
            far = fars.get(cam)
            if far is None:
                continue
            Exporter.apply_camera_far_for_scene(
                cam, far, log_fn=self._log,
                keep_clip=self.pb_bypass_clip_cb.isChecked())
            if far > max_far:
                max_far = far
        return max_far if max_far > 0 else None

    @staticmethod
    def _playblast_far_clip(camera):
        """Far clip for the main playblast: the camera's current
        farClipPlane -- already fit a few units past the farthest object
        (geo, camera path and any sky dome) by the auto-fit and sky-dome
        passes -- plus a small margin. Falls back to PLAYBLAST_FAR_FALLBACK
        when the camera has no usable shape/clip (e.g. no geo configured)."""
        far = 0.0
        if camera and cmds.objExists(camera):
            for cs in (cmds.listRelatives(
                    camera, shapes=True, type="camera") or []):
                try:
                    far = max(far, cmds.getAttr(cs + ".farClipPlane"))
                except Exception:
                    pass
        if far <= 0:
            return PLAYBLAST_FAR_FALLBACK
        return far + PLAYBLAST_FAR_MARGIN

    def _resolve_skydomes(self):
        """Work out which scene nodes count as an existing sky dome.

        Definitely named domes (SKYDOME_NAME_KEYWORDS, which includes a
        bare 'dome') are taken as-is. Ambiguously named nodes are
        confirmed with the user, one popup each -- none are ambiguous
        while SKYDOME_AMBIGUOUS_KEYWORDS is empty, so no popup fires.
        Returns ``(artist_domes, confirmed)``
        where ``artist_domes`` is every existing dome EXCEPT our own
        EG_skydome (so the caller can decide whether to build one) and
        ``confirmed`` is the user-approved ambiguous subset the witness
        pass must also hide (definite domes it re-finds by name)."""
        definite = [
            d for d in Exporter._find_skydomes()
            if d.rsplit("|", 1)[-1].rsplit(":", 1)[-1] != SKYDOME_NAME]
        confirmed = []
        for cand in Exporter._find_skydome_candidates():
            short = cand.rsplit("|", 1)[-1]
            if self._confirm_dialog(
                    "Sky Dome?",
                    "'{}' might be a sky dome.\n\nTreat it as the scene's "
                    "sky dome -- hide it from the qc render and skip "
                    "building one?".format(short),
                    buttons=["Yes", "No"]) == "Yes":
                confirmed.append(cand)
        return definite + confirmed, confirmed

    def _note_stale_eg_skydome(self):
        """Report -- but do not touch -- an EG_skydome a previous run left
        in the scene, when "Include Skydome" is off.

        This used to DELETE the dome, on the grounds that the playblast is
        a viewport capture that would otherwise show it. It would not: the
        plate is only pushed out past a dome when we build one, so with the
        box unchecked a stale dome stays behind the image plane and is
        never rendered, and the exports are selection based so it cannot
        reach them either. Deleting nodes out of the artist's scene bought
        nothing, so it no longer happens.
        """
        for dome in Exporter._find_eg_skydomes():
            self._log(
                "Sky dome off; leaving the existing '{}' in the scene, "
                "out of the exports.".format(SKYDOME_NAME))
            break

    def _prepare_skydome(self, geo_nodes, camera, start_frame, end_frame,
                         artist_domes):
        """Ensure a sky dome backs the tracked camera for the exports.

        If the artist already has one (*artist_domes*, resolved by the
        caller via _resolve_skydomes) it is left untouched -- theirs to
        manage, and only hidden from the qc render later -- and this
        returns None. Otherwise any stale EG_skydome is rebuilt sized to
        enclose *geo_nodes* plus the camera path, centred on y=0 so it
        reads as a dome standing on the ground; the tracked camera's image
        plane and far clip are then re-fitted to sit BEHIND the finished
        dome, so it draws as a wireframe grid over the plate instead of
        being occluded by it; and the dome is returned so the caller can
        add it to the export selection (it persists in the exported files
        but is hidden from the qc render).
        """
        if artist_domes:
            self._log(
                "Sky dome present ({}); leaving it, hiding it from the "
                "qc render.".format(artist_domes[0].rsplit("|", 1)[-1]))
            return None
        frames = list(range(int(start_frame), int(end_frame) + 1))
        bounds = Exporter._geo_camera_bounds(geo_nodes, camera, frames)
        if not bounds:
            return None
        # Ground the dome: putting its centre (the sphere equator) on y=0
        # stands it on the ground instead of floating it at the geo/camera
        # bbox mid-height, and _create_skydome hangs the rim itself a
        # SKYDOME_GROUND_SKIRT below that, out of sight under the ground
        # plane. Only X and Z come from the bbox centre. Dropping the
        # centre by cy moves every
        # enclosed point up to |cy| further from it, so the reaches (which
        # were measured from the bbox centre) grow by that much before the
        # margin is applied.
        #
        # The radius deliberately does NOT read plate_depth. It used to,
        # to push the dome clear of the image plane -- but the plate is now
        # re-fitted behind the finished dome instead, so a dome sized off
        # the plate would feed on a depth it had itself pushed out and grow
        # by half again on every export (measured: 227 -> 490 -> 818 ->
        # 1228 over four runs of a shot with no assigned geo, where the
        # auto-fit pass that would otherwise reset the plate is skipped).
        cx, cy, cz = bounds["center"]
        radius = (max(
            bounds["geo_reach"],
            bounds["cam_reach"],
        ) + abs(cy)) * SKYDOME_RADIUS_MARGIN
        if radius <= 0:
            return None
        # The dome is an optional backdrop; a build glitch must not abort
        # the export, so degrade to no dome on failure.
        try:
            # Drop any stale EG_skydome so the size tracks the scene.
            # _find_eg_skydomes, not _find_skydomes: the artist-dome early
            # return above means only our own dome can be standing here
            # today, but the broad finder would happily delete an artist's
            # dome the moment that guard moved.
            for d in Exporter._find_eg_skydomes():
                try:
                    cmds.delete(d)
                except Exception:
                    pass
            dome = Exporter._create_skydome((cx, 0.0, cz), radius)
            # Re-fit the plate BEHIND the dome we just built.
            #
            # The auto-fit pass that ran before this one put
            # imagePlane.depth just past the farthest geo, and the dome is
            # sized to clear that plate by at least 25% -- so with the
            # plate left where it is the dome is always occluded by it and
            # never reaches the main playblast, no matter the shot. Pushing
            # the plate out past the dome's far side restores the intended
            # read: the wireframe grid over the plate, plate behind it.
            #
            # cam_reach is measured from the geo/camera bbox centre, but
            # the dome is grounded at y=0, so the eye can be up to |cy|
            # further from the dome's centre than from that one -- hence
            # the extra abs(cy) here.  Adding the radius gives the far side
            # of the shell from the worst camera position.
            #
            # Only ever pushed OUT, never pulled in: a plate already
            # sitting further back than the dome needs is the artist's
            # call, and shrinking it could newly bury geo they never
            # assigned to us behind it.
            dome_far = bounds["cam_reach"] + abs(cy) + radius
            Exporter.apply_camera_far_for_scene(
                camera,
                max(bounds["plate_depth"], dome_far + 1.0),
                log_fn=self._log,
                keep_clip=self.pb_bypass_clip_cb.isChecked())
        except Exception as exc:
            self._log("Sky dome build failed; skipping it. See "
                      "Script Editor.")
            sys.stderr.write(
                LOG_PREFIX + " Sky dome build failed: {}\n".format(exc))
            return None
        self._log("Built sky dome '{}' (radius {:.0f}).".format(
            SKYDOME_NAME, radius))
        return dome

    # ------------------------------------------------------------------
    # Progress Bar
    # ------------------------------------------------------------------

    def _widget_alive(self, widget):
        """Return True if a Qt widget's C++ object still exists."""
        try:
            widget.isVisible()
            return True
        except RuntimeError:
            return False

    def _reset_progress(self, total_steps):
        self._progress_total = max(total_steps, 1)
        self._progress_done = 0
        try:
            if self._widget_alive(self.progress_bar):
                self.progress_bar.setValue(0)
                self.progress_bar.setVisible(True)
            if self._widget_alive(self.progress_label):
                self.progress_label.setText("0%")
                self.progress_label.setVisible(True)
            if self._widget_alive(self.cancel_btn):
                self.cancel_btn.setVisible(True)
            self._pump_events()
        except Exception:
            pass
        self._check_cancel()

    def _advance_progress(self):
        self._progress_done += 1
        pct = int(
            (self._progress_done / float(self._progress_total)) * 100)
        try:
            if self._widget_alive(self.progress_bar):
                self.progress_bar.setValue(min(pct, 100))
            if self._widget_alive(self.progress_label):
                self.progress_label.setText("{}%".format(
                    min(pct, 100)))
            self._pump_events()
        except Exception:
            pass
        self._check_cancel()

    def _hide_progress(self):
        try:
            if self._widget_alive(self.progress_bar):
                self.progress_bar.setVisible(False)
            if self._widget_alive(self.progress_label):
                self.progress_label.setVisible(False)
            if self._widget_alive(self.cancel_btn):
                self.cancel_btn.setVisible(False)
        except Exception:
            pass

    def _pump_events(self):
        """Pump the Qt event loop so the progress widgets repaint;
        cmds.refresh(force=True) here forced a full VP2 re-render per
        progress tick for no UI benefit.

        During an export user input is let through too, so a Cancel
        click is delivered; _ExportInputBlocker keeps it from reaching
        anything but the Cancel button.
        """
        if self._input_blocker is not None:
            QApplication.processEvents()
        else:
            QApplication.processEvents(
                QEventLoop.ExcludeUserInputEvents)

    def _on_cancel_export(self):
        """Cancel button: flag the run to stop at the next checkpoint.

        The export cannot be interrupted inside a single Maya command (a
        playblast, a bake, one format's write), so the click lands at the
        next progress tick. The button greys out at once so one click is
        visibly enough.
        """
        if self._cancel_requested:
            return
        self._cancel_requested = True
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText("Cancelling...")
        self._log("Cancelling: stopping after the current step...")

    def _check_cancel(self):
        if self._cancel_requested:
            raise ExportCancelled()

    # ------------------------------------------------------------------
    # Scene snapshot (restores the artist's scene after every export)
    # ------------------------------------------------------------------

    def _take_scene_snapshot(self):
        """Write the live scene to a temp file so that
        _restore_scene_snapshot can put it back exactly, however the
        export ends: success, failure, error or Cancel.

        Undo chunks cannot do this job. Measured in Maya 2026: undo
        leaves an imported reference imported (its nodes stay, the
        reference node is gone) and leaves an OpenMaya-built mesh in the
        scene, and the exports do both. The queue can also be finite or
        switched off by the artist.

        exportAll rather than rename + save keeps the artist's scene
        name in place the whole time and fires export callbacks instead
        of studio save hooks; the reopened file measured identical
        either way (unsaved nodes, reference edits, current time,
        playback range, render settings).

        The snapshot is written beside the scene, not in the temp
        folder: Maya resolves a relative reference path against the
        folder the file is opened from, so a snapshot reopened from
        %TEMP% came back with those references missing (measured in
        Maya 2026). The temp folder is only the fallback for a scene
        folder that cannot be written to; the restore then checks
        every reference came back.

        Returns False if no snapshot could be written. The export must
        then not start, since nothing could put the scene back.
        """
        scene_path = cmds.file(query=True, sceneName=True)
        if not scene_path:
            self._log("Scene must be saved before exporting.")
            return False
        modified = cmds.file(query=True, modified=True)
        loaded_refs = self._loaded_reference_nodes()
        try:
            tmp_scene, tmp_dir = self._export_scene_copy(
                scene_path, "snapshot")
        except Exception as exc:
            self._log("Could not save a scene snapshot, so the export "
                      "did not start. See Script Editor.")
            sys.stderr.write(
                LOG_PREFIX + " Scene snapshot failed: {}\n".format(exc))
            self._confirm_dialog(
                "Export Not Started",
                "Export Genie {}\n\nThe scene could not be saved to a "
                "temporary snapshot, so it could not be put back after "
                "the export. Nothing was changed.\n\n{}".format(
                    TOOL_VERSION, exc))
            return False
        self._scene_snapshot = {
            "scene": scene_path,
            "tmp": tmp_scene,
            "dir": tmp_dir,
            "modified": modified,
            "selection": cmds.ls(selection=True, long=True) or [],
            "loaded_refs": loaded_refs,
        }
        self._log("Scene snapshot saved.")
        return True

    @staticmethod
    def _export_scene_copy(scene_path, tag):
        """exportAll the live scene to a copy and return (path, tmp_dir).

        The copy goes beside the scene as <stem>__ExportGenie_<tag><ext>:
        Maya resolves a relative reference path against the folder a
        file is opened from, so a copy reopened from %TEMP% loses those
        references (measured, Maya 2026). Only if the scene folder
        cannot be written does it fall back to a new temp folder, which
        is returned as tmp_dir (None otherwise) for cleanup.

        exportAll rather than rename + save keeps the scene name and
        fires export callbacks instead of studio save hooks.
        """
        import tempfile
        stem, ext = os.path.splitext(os.path.basename(scene_path))
        file_type = "mayaAscii" if ext.lower() == ".ma" else "mayaBinary"
        path = os.path.join(
            os.path.dirname(scene_path),
            "{}__ExportGenie_{}{}".format(stem, tag, ext))
        try:
            cmds.file(path, exportAll=True, preserveReferences=True,
                      force=True, type=file_type)
            return path, None
        except Exception as exc:
            sys.stderr.write(
                LOG_PREFIX + " Writing {} beside the scene failed ({}); "
                "using the temp folder.\n".format(tag, exc))
        tmp_dir = tempfile.mkdtemp(prefix="ExportGenie_{}_".format(tag))
        path = os.path.join(tmp_dir, os.path.basename(scene_path))
        try:
            cmds.file(path, exportAll=True, preserveReferences=True,
                      force=True, type=file_type)
        except Exception:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise
        return path, tmp_dir

    def _reopen_scene_copy(self, path, scene_path):
        """Open a copy written by _export_scene_copy and rename the scene
        back to *scene_path*.

        Maya raises on read errors (a missing reference, say) even when
        the file did open, so success is judged by what is loaded.
        Raises RuntimeError if the copy did not open.
        """
        error = None
        try:
            cmds.file(path, open=True, force=True)
        except Exception as exc:
            error = exc
        opened = cmds.file(query=True, sceneName=True) or ""
        if (os.path.normcase(os.path.normpath(opened))
                != os.path.normcase(os.path.normpath(path))):
            raise RuntimeError(
                "Could not reopen {}: {}".format(path, error))
        if error is not None:
            self._log("Scene reopened with read errors. See Script "
                      "Editor.")
            sys.stderr.write(
                LOG_PREFIX + " Reopen read errors: {}\n".format(error))
        cmds.file(rename=scene_path)

    @staticmethod
    def _loaded_reference_nodes():
        """Names of the scene's loaded reference nodes."""
        loaded = set()
        for rn in cmds.ls(type="reference") or []:
            if rn.endswith("sharedReferenceNode"):
                continue
            try:
                if cmds.referenceQuery(rn, isLoaded=True):
                    loaded.add(rn)
            except Exception:
                pass
        return loaded

    @staticmethod
    def _discard_snapshot(snap):
        """Delete a snapshot written by _take_scene_snapshot."""
        if snap.get("dir"):
            shutil.rmtree(snap["dir"], ignore_errors=True)
        else:
            try:
                os.remove(snap["tmp"])
            except OSError:
                pass

    def _restore_scene_snapshot(self):
        """Reopen the snapshot from _take_scene_snapshot under the
        artist's scene name. A no-op when there is none, so every exit
        path can call it.

        The reopen clears the dirty flag and the selection, so both are
        put back: a scene with unsaved work must still prompt on close.
        The undo queue does not survive a reopen.

        If the reopen fails the snapshot is kept and its path reported
        rather than falling back to the file on disk, which would
        silently drop the artist's unsaved work.
        """
        snap = self._scene_snapshot
        if not snap:
            return
        self._scene_snapshot = None
        open_error = None
        try:
            cmds.file(snap["tmp"], open=True, force=True)
        except Exception as exc:
            # Maya raises on read errors (a missing reference, say)
            # even when the file did open, so check what is loaded.
            open_error = exc

        def _norm(path):
            return os.path.normcase(os.path.normpath(path or ""))

        if _norm(cmds.file(query=True, sceneName=True)) != _norm(
                snap["tmp"]):
            # Whatever is open now is not the artist's scene (most
            # likely the export-modified one, still under their file
            # name). Rename it so Ctrl+S cannot overwrite their file.
            import tempfile
            stem, ext = os.path.splitext(os.path.basename(snap["scene"]))
            try:
                cmds.file(rename=os.path.join(
                    tempfile.gettempdir(),
                    "{}__EXPORT_MODIFIED_do_not_save{}".format(stem, ext)))
            except Exception:
                pass
            self._log("Scene restore failed! The pre-export scene is "
                      "saved at: " + snap["tmp"])
            sys.stderr.write(
                LOG_PREFIX + " Scene restore failed: {}\n".format(
                    open_error))
            self._confirm_dialog(
                "Scene Restore Failed",
                "Export Genie {}\n\nThe scene could not be put back "
                "after the export. Your pre-export scene, including "
                "unsaved changes, is saved at:\n\n{}\n\nThe scene "
                "open now was modified by the export and has been "
                "renamed so saving it cannot overwrite your file."
                .format(TOOL_VERSION, snap["tmp"]))
            return
        cmds.file(rename=snap["scene"])
        cmds.file(modified=snap["modified"])
        sel = [n for n in snap["selection"] if cmds.objExists(n)]
        if sel:
            cmds.select(sel, replace=True)
        else:
            cmds.select(clear=True)
        # A reference that was loaded before the export but is not now
        # did not resolve on reopen; keep the snapshot so nothing is lost.
        missing = sorted(
            set(snap.get("loaded_refs") or ())
            - self._loaded_reference_nodes())
        if open_error is None and not missing:
            self._discard_snapshot(snap)
            self._log("Scene restored.")
        else:
            sys.stderr.write(
                LOG_PREFIX + " Scene restored with read errors: "
                "{} Missing references: {}\n".format(
                    open_error, ", ".join(missing) or "none"))
            self._log("Scene restored, with read errors. See Script "
                      "Editor. Snapshot kept at: " + snap["tmp"])
            if missing:
                self._confirm_dialog(
                    "References Missing After Export",
                    "Export Genie {}\n\nThese references did not load "
                    "when the scene was put back:\n\n{}\n\nDo not "
                    "save over your scene before checking. The "
                    "pre-export scene is kept at:\n\n{}".format(
                        TOOL_VERSION, "\n".join(missing), snap["tmp"]))

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    @staticmethod
    def _export_naming():
        """Return (scene_base, version_str, folder_name) for the open scene.

        Pre Pro 3d publishing: one unversioned "<shot>_<plate>_prePro3d"
        folder per shot, with each product (cam / charMM / KTHead)
        versioned in its own file names. The version comes from the
        scene file name, e.g. "TABL0011_pl01_cam_v04.ma" -> v04.
        version_str is None when the scene name has no _v## version.
        """
        scene_path = cmds.file(query=True, sceneName=True) or ""
        scene_short = os.path.basename(scene_path)
        if not scene_short:
            return "", None, ""
        version_str, _ = VersionParser.parse(scene_short)
        scene_base = VersionParser.get_scene_base_name(scene_short)
        return (scene_base, version_str,
                "{}_{}".format(scene_base, EXPORT_FOLDER_SUFFIX))

    def _validate_shared(self):
        errors = []
        warnings = []

        scene_path = cmds.file(query=True, sceneName=True)
        if not scene_path:
            errors.append("Scene has not been saved. Please save first.")

        export_root = self.export_root_field.text().strip()
        if not export_root:
            errors.append("Export root directory is not set.")
        elif not os.path.isdir(export_root):
            errors.append(
                "Export root directory does not exist:\n" + export_root)

        start_frame = self.start_frame_spin.value()
        end_frame = self.end_frame_spin.value()
        if end_frame <= start_frame:
            errors.append("End frame must be greater than start frame.")

        scene_base, version_str, folder_name = self._export_naming()
        if scene_path and not version_str:
            errors.append(
                "Scene file name has no version (e.g. "
                "SHOT_pl01_cam_v01.ma). The export version is taken "
                "from it.")
            version_str = "v01"

        return (errors, warnings, export_root, version_str, scene_base,
                folder_name, start_frame, end_frame)

    def _validate_camera_track(self):
        errors, warnings, export_root, version_str, scene_base, \
            folder_name, start_frame, end_frame = self._validate_shared()

        do_ma = self.ct_ma_checkbox.isChecked()
        do_jsx = self.ct_jsx_checkbox.isChecked()
        do_fbx = self.ct_fbx_checkbox.isChecked()
        do_abc = self.ct_abc_checkbox.isChecked()
        do_usd = self.ct_usd_checkbox.isChecked()
        do_mov = self.ct_mov_checkbox.isChecked()
        do_array = self.ct_array_checkbox.isChecked()
        do_nk = self.ct_nk_checkbox.isChecked()
        if not (do_ma or do_jsx or do_fbx or do_abc
                or do_usd or do_mov or do_array or do_nk):
            errors.append("No export format selected.")

        cameras = []
        for i, entry in enumerate(self.ct_camera_entries):
            c = entry["field"].text().strip()
            if c:
                cameras.append(c)
            suffix = "" if i == 0 else " {}".format(i + 1)
            if c and not cmds.objExists(c):
                errors.append(
                    "Camera{} '{}' no longer exists in the "
                    "scene.".format(suffix, c))

        geo_roots = []
        for i, entry in enumerate(self.ct_geo_fields):
            g = entry["field"].text().strip()
            if g:
                geo_roots.append(g)
            suffix = "" if i == 0 else " {}".format(i + 1)
            if g and not cmds.objExists(g):
                errors.append(
                    "Geo Group{} '{}' no longer exists in the scene.".format(
                        suffix, g))

        obj_tracks = []
        for i, entry in enumerate(self.ct_obj_track_entries):
            o = entry["field"].text().strip()
            if o:
                obj_tracks.append(o)
            suffix = "" if i == 0 else " {}".format(i + 1)
            if o and not cmds.objExists(o):
                errors.append(
                    "Object Track{} '{}' no longer exists in the "
                    "scene.".format(suffix, o))

        has_cameras = bool(cameras)
        has_geo = bool(geo_roots or obj_tracks)
        if do_ma and not has_cameras and not has_geo:
            errors.append(
                "MA export enabled but no Camera or Geo Node assigned.")
        if do_jsx and not has_cameras and not has_geo:
            errors.append(
                "JSX export enabled but no Camera or Geo Node assigned.")
        if do_fbx and not (has_cameras or has_geo):
            errors.append(
                "FBX export enabled but no Camera or Geo Node assigned.")
        if do_abc and not (has_cameras or has_geo):
            errors.append(
                "Alembic export enabled but no Camera or Geo Node assigned.")
        if do_usd and not (has_cameras or has_geo):
            errors.append(
                "USD export enabled but no Camera or Geo Node assigned.")
        for enabled, label in ((do_mov, "Playblast"),
                               (do_array, "Array Cam"),
                               (do_nk, "Nuke script")):
            if enabled and not has_cameras:
                errors.append(
                    "{} export enabled but no Camera assigned.".format(
                        label))

        assigned = []
        for i, c in enumerate(cameras):
            suffix = "" if i == 0 else " {}".format(i + 1)
            assigned.append(("Camera{}".format(suffix), c))
        for i, g in enumerate(geo_roots):
            suffix = "" if i == 0 else " {}".format(i + 1)
            assigned.append(("Geo Group{}".format(suffix), g))
        for i, o in enumerate(obj_tracks):
            suffix = "" if i == 0 else " {}".format(i + 1)
            assigned.append(("Object Track{}".format(suffix), o))
        self._check_name_collisions(errors, assigned)

        if do_jsx:
            # The same list and file naming the export uses, so the
            # check catches exactly the OBJs that would overwrite each
            # other (Windows file names ignore case). Tracker groups
            # and locators become AE nulls and write no OBJ.
            by_file = {}
            for c in self._jsx_geo_children(
                    Exporter._filter_hidden_layers(
                        [n for n in geo_roots + obj_tracks
                         if cmds.objExists(n)]),
                    [c for c in cameras if cmds.objExists(c)]):
                short = c.rsplit("|", 1)[-1].lower()
                if "chisels" in short or "nulls" in short:
                    continue
                if cmds.listRelatives(c, shapes=True, type="locator"):
                    continue
                by_file.setdefault(
                    FolderManager.ae_geo_token(c).lower(), []).append(c)
            for nodes in by_file.values():
                if len(nodes) > 1:
                    errors.append(
                        "Name collision: {} would all write the same "
                        "After Effects OBJ file. Please rename them to "
                        "be unique.".format(", ".join(
                            "'{}'".format(n) for n in nodes)))

        has_stmap = bool(
            (self.ct_stmap_undistort_field
             and self.ct_stmap_undistort_field.text().strip())
            or (self.ct_stmap_redistort_field
                and self.ct_stmap_redistort_field.text().strip()))
        if has_stmap and not (self.ct_stmap_sy_checkbox.isChecked()
                              or self.ct_stmap_3de_checkbox.isChecked()):
            errors.append(
                "STMaps assigned: choose whether they were exported "
                "from SynthEyes or 3DEqualizer.")

        warnings.extend(Exporter._scale_warnings(cameras, start_frame))
        if has_stmap and cameras:
            warnings.extend(Exporter._resolution_warnings(
                cameras[0],
                self.ct_stmap_undistort_field.text().strip(),
                self.ct_stmap_redistort_field.text().strip(),
                self.ct_raw_plate_field.text().strip()))
        return errors, warnings

    def _validate_matchmove(self):
        errors, warnings, export_root, version_str, scene_base, \
            folder_name, start_frame, end_frame = self._validate_shared()

        do_ma = self.mm_ma_checkbox.isChecked()
        do_fbx = self.mm_fbx_checkbox.isChecked()
        do_abc = self.mm_abc_checkbox.isChecked()
        do_usd = False  # USD temporarily disabled for matchmove
        do_mov = self.mm_mov_checkbox.isChecked()
        if not (do_ma or do_fbx or do_abc or do_usd or do_mov):
            errors.append("No export format selected.")

        camera = (self.mm_camera_entries[0]["field"].text().strip()
                  if self.mm_camera_entries else "")

        proxy_geos = []
        for i, entry in enumerate(self.mm_static_geo_fields):
            pg = entry["field"].text().strip()
            if pg:
                proxy_geos.append(pg)
            suffix = "" if i == 0 else " {}".format(i + 1)
            if pg and not cmds.objExists(pg):
                errors.append(
                    "Static Geo{} '{}' no longer exists in the scene.".format(
                        suffix, pg))

        rig_roots = []
        geo_roots = []
        for i, pair in enumerate(self.mm_rig_geo_pairs):
            r = pair["rig_field"].text().strip()
            g = pair["geo_field"].text().strip()
            if r:
                rig_roots.append(r)
            if g:
                geo_roots.append(g)
            suffix = "" if i == 0 else " {}".format(i + 1)
            if r and not cmds.objExists(r):
                errors.append(
                    "Main Rig Group{} '{}' no longer exists in the "
                    "scene.".format(suffix, r))
            if g and not cmds.objExists(g):
                errors.append(
                    "Mesh Group{} '{}' no longer exists in the "
                    "scene.".format(suffix, g))

        if do_ma and not any(geo_roots + rig_roots + [camera]):
            errors.append(
                "MA export enabled but no roles assigned (nothing to export).")
        if do_fbx and not (geo_roots or rig_roots):
            errors.append(
                "FBX export enabled but no Mesh Group or Main Rig "
                "Group assigned.")
        if do_abc and not (geo_roots or rig_roots):
            errors.append(
                "Alembic export enabled but no Mesh Group or "
                "Main Rig Group assigned.")
        if do_usd and not (geo_roots or rig_roots):
            errors.append(
                "USD export enabled but no Mesh Group or "
                "Main Rig Group assigned.")

        if camera and not cmds.objExists(camera):
            errors.append(
                "Camera '{}' no longer exists in the scene.".format(camera))
        if do_mov and not camera:
            errors.append("Playblast export enabled but no Camera assigned.")

        assigned = []
        if camera:
            assigned.append(("Camera", camera))
        for i, pg in enumerate(proxy_geos):
            suffix = "" if i == 0 else " {}".format(i + 1)
            assigned.append(("Static Geo{}".format(suffix), pg))
        for i, pair in enumerate(self.mm_rig_geo_pairs):
            r = pair["rig_field"].text().strip()
            g = pair["geo_field"].text().strip()
            suffix = "" if i == 0 else " {}".format(i + 1)
            if r:
                assigned.append(("Main Rig Group{}".format(suffix), r))
            if g:
                assigned.append(("Mesh Group{}".format(suffix), g))
        self._check_name_collisions(errors, assigned)

        if self.tpose_checkbox.isChecked():
            tpose_frame = self.tpose_frame_spin.value()
            if tpose_frame >= start_frame:
                warnings.append(
                    "T-pose frame ({}) is not before start frame "
                    "({}). The T-pose will not be a distinct frame "
                    "in the export.".format(tpose_frame, start_frame))

        warnings.extend(Exporter._scale_warnings(
            [camera] if camera else [], start_frame))
        return errors, warnings

    def _validate_face_track(self):
        errors, warnings, export_root, version_str, scene_base, \
            folder_name, start_frame, end_frame = self._validate_shared()

        do_ma = self.ft_ma_checkbox.isChecked()
        do_fbx = self.ft_fbx_checkbox.isChecked()
        do_abc = self.ft_abc_checkbox.isChecked()
        do_usd = self.ft_usd_checkbox.isChecked()
        do_mov = self.ft_mov_checkbox.isChecked()
        if not (do_ma or do_fbx or do_abc or do_usd or do_mov):
            errors.append("No export format selected.")

        camera = (self.ft_camera_entries[0]["field"].text().strip()
                  if self.ft_camera_entries else "")
        static_geo_list = [
            e["field"].text().strip()
            for e in self.ft_static_geo_entries
            if e["field"].text().strip()]
        static_geo = static_geo_list[0] if static_geo_list else ""

        face_meshes = []
        for i, entry in enumerate(self.ft_face_mesh_entries):
            fm = entry["field"].text().strip()
            if fm:
                face_meshes.append(fm)
            suffix = "" if i == 0 else " {}".format(i + 1)
            if fm and not cmds.objExists(fm):
                errors.append(
                    "Face Mesh{} '{}' no longer exists in the "
                    "scene.".format(suffix, fm))

        if do_fbx and not face_meshes:
            errors.append("FBX export enabled but no Face Mesh assigned.")
        if do_usd and not face_meshes:
            errors.append("USD export enabled but no Face Mesh assigned.")
        if do_ma and not any(face_meshes + [camera]):
            errors.append(
                "MA export enabled but no roles assigned (nothing to export).")
        if do_mov and not camera:
            errors.append("Playblast export enabled but no Camera assigned.")
        if do_abc:
            if not any(face_meshes + static_geo_list + [camera]):
                errors.append(
                    "ABC export enabled but no roles assigned "
                    "(nothing to export).")
            # ABC is the only format that reads past Static Geo 1, so its
            # extra entries are only worth validating when ABC is on --
            # a stale entry 2 must not block an MA-only export.
            for i, sg in enumerate(static_geo_list[1:], start=2):
                if not cmds.objExists(sg):
                    errors.append(
                        "Static Geo {} '{}' no longer exists in the "
                        "scene.".format(i, sg))

        for role_name, value in [
            ("Camera", camera),
            ("Static Geo", static_geo),
        ]:
            if value and not cmds.objExists(value):
                errors.append(
                    "{} '{}' no longer exists in the scene.".format(
                        role_name, value))

        assigned = []
        if camera:
            assigned.append(("Camera", camera))
        if static_geo:
            assigned.append(("Static Geo", static_geo))
        for i, entry in enumerate(self.ft_face_mesh_entries):
            fm = entry["field"].text().strip()
            suffix = "" if i == 0 else " {}".format(i + 1)
            if fm:
                assigned.append(("Face Mesh{}".format(suffix), fm))
        self._check_name_collisions(errors, assigned)

        return errors, warnings

    @staticmethod
    def _jsx_geo_children(roots, cameras):
        """The nodes the JSX export turns into AE layers: each root's
        child transforms (the root itself when it has none), minus any
        that hold an exported camera. Shared by the export and its
        validation so both work from the same list."""
        children = []
        for gr in roots:
            if not cmds.objExists(gr):
                continue
            kids = cmds.listRelatives(
                gr, children=True, type="transform",
                fullPath=True) or []
            children.extend(kids or cmds.ls(gr, long=True) or [gr])
        for cam in cameras:
            children = [
                c for c in children
                if not Exporter._is_descendant_of(cam, c)]
        return children

    @staticmethod
    def _check_name_collisions(errors, assigned_nodes):
        seen = {}
        for role, node in assigned_nodes:
            if node in seen:
                errors.append(
                    "Name collision: '{}' is assigned to both {} "
                    "and {}.".format(node, seen[node], role))
            else:
                seen[node] = role

        # Only the first camera is renamed to cam_main (extras keep
        # their names), and one already called cam_main is left alone:
        # compare its short name, as the export's rename does.
        first_cam = next(
            (n for r, n in assigned_nodes if r == "Camera"), None)
        if first_cam:
            short = first_cam.rsplit("|", 1)[-1].rsplit(":", 1)[-1]
            if short != "cam_main" and cmds.objExists("cam_main"):
                errors.append(
                    "Name collision: A node named 'cam_main' already "
                    "exists. The camera will be renamed to 'cam_main' "
                    "during export, which would conflict.")

    @staticmethod
    def _check_obj_name_collisions(errors, geo_root, camera):
        children = cmds.listRelatives(
            geo_root, children=True, type="transform") or []
        if not children:
            return
        if camera:
            children = [
                c for c in children
                if not Exporter._is_descendant_of(camera, c)]
        children = [
            c for c in children
            if "chisels" not in c.lower()
            and "nulls" not in c.lower()]
        name_count = {}
        for c in children:
            short = c.rsplit("|", 1)[-1].rsplit(":", 1)[-1]
            name_count.setdefault(short, []).append(c)
        for short, nodes in name_count.items():
            if len(nodes) > 1:
                errors.append(
                    "Name collision: Multiple geo children share the "
                    "name '{}'. OBJ files would overwrite each other. "
                    "Please rename them to be unique.".format(short))

    # ------------------------------------------------------------------
    # Export Orchestration
    # ------------------------------------------------------------------

    def _on_export(self):
        self.log_field.clear()

        active_tab = self._get_active_tab()
        if active_tab is None:
            self._confirm_dialog(
                "Select an Export Tab",
                "Playblast Settings are shared settings and don't "
                "export on their own. Switch to the Camera Track, "
                "Matchmove, or Face Track tab and click Export there.")
            return
        # Block playblast exports until the artist has saved a
        # username  -- it's burned into the top-left of every movie.
        mov_cb = {
            TAB_CAMERA_TRACK: self.ct_mov_checkbox,
            TAB_MATCHMOVE: self.mm_mov_checkbox,
            TAB_FACE_TRACK: self.ft_mov_checkbox,
        }.get(active_tab)
        if mov_cb and mov_cb.isChecked() and not self._require_username():
            return

        # Each export snapshots the scene once validation passes and
        # restores it on its way out; the restore here only catches a
        # Cancel or an error that escaped before the export's own one.
        self._cancel_requested = False
        if self._widget_alive(self.cancel_btn):
            self.cancel_btn.setText("Cancel")
            self.cancel_btn.setEnabled(True)
        self._input_blocker = _ExportInputBlocker(self.cancel_btn)
        QApplication.instance().installEventFilter(self._input_blocker)
        try:
            if active_tab == TAB_CAMERA_TRACK:
                self._export_camera_track()
            elif active_tab == TAB_MATCHMOVE:
                self._export_matchmove()
            else:
                self._export_face_track()
        except ExportCancelled:
            self._restore_scene_snapshot()
            self._hide_progress()
            self._log("Export cancelled.")
            self._confirm_dialog(
                "Export Cancelled",
                "Export Genie {}\n\nThe export was cancelled and the "
                "scene put back the way it was.\n\nFiles already "
                "written to the export folder were left in "
                "place.".format(TOOL_VERSION))
        finally:
            self._restore_scene_snapshot()
            QApplication.instance().removeEventFilter(self._input_blocker)
            self._input_blocker = None
            self._hide_progress()

    # ------------------------------------------------------------------
    # Render Preview
    # ------------------------------------------------------------------

    def _build_preview_button_row(self):
        """Build the (separator, button) widget pair for a tab's
        bottom 'Render Preview' row. Each tab owns its own button;
        all of them are tracked in self._preview_buttons so the
        existing label-toggle logic flips them in unison.
        """
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color: #555;")
        btn = QPushButton("Render Preview")
        btn.setFixedHeight(28)
        btn.setToolTip(
            "Render current frame and open in image viewer.")
        btn.clicked.connect(self._render_preview_frame)
        self._preview_buttons.append(btn)
        return sep, btn

    @staticmethod
    def _camera_far_state(camera):
        """Return {plug: value} for the attributes _auto_fit_camera_far
        writes on *camera*: each camera shape's farClipPlane and the
        depth of every image plane attached to it."""
        plugs = []
        for cs in cmds.listRelatives(
                camera, shapes=True, type="camera") or []:
            plugs.append(cs + ".farClipPlane")
            plugs.extend(
                ip + ".depth" for ip in cmds.listConnections(
                    cs + ".imagePlane", type="imagePlane") or [])
        return dict((p, cmds.getAttr(p)) for p in plugs)

    @staticmethod
    def _playblast_color_state():
        """The scene's playblast color-management attributes, for
        telling whether a preview changed them."""
        state = {}
        for attr in ("playblastOutputTransformEnabled",
                     "playblastOutputUseViewTransform",
                     "playblastOutputTransformName"):
            try:
                state[attr] = cmds.getAttr(
                    "defaultColorMgtGlobals." + attr)
            except Exception:
                state[attr] = None
        return state

    def _restore_camera_far_state(self, far_state, was_modified):
        """Put back values recorded by _camera_far_state, unlocking and
        re-locking any plug the scene ships locked (the auto-fit does
        the same), and the scene's dirty flag with them."""
        for plug, value in far_state.items():
            try:
                if cmds.getAttr(plug) == value:
                    continue
                locked = cmds.getAttr(plug, lock=True)
                if locked:
                    cmds.setAttr(plug, lock=False)
                cmds.setAttr(plug, value)
                if locked:
                    cmds.setAttr(plug, lock=True)
            except Exception as exc:
                self._log("Could not restore {}. See Script "
                          "Editor.".format(plug))
                sys.stderr.write(
                    LOG_PREFIX + " Restore {} failed: {}\n".format(
                        plug, exc))
        cmds.file(modified=was_modified)

    def _render_preview_frame(self):
        """Render the current frame and open it in the system viewer."""
        import tempfile as _tf
        import glob as _glob

        active_tab = self._get_active_tab()
        if active_tab is None:
            self._confirm_dialog(
                "Select an Export Tab",
                "Playblast Settings are shared settings and don't "
                "preview on their own. Switch to the Camera Track, "
                "Matchmove, or Face Track tab and click Render "
                "Preview Frame there.")
            return

        # Resolve camera from the active tab
        if active_tab == TAB_CAMERA_TRACK:
            camera = (self.ct_camera_entries[0]["field"].text().strip()
                      if self.ct_camera_entries else "")
        elif active_tab == TAB_MATCHMOVE:
            camera = (self.mm_camera_entries[0]["field"].text().strip()
                      if self.mm_camera_entries else "")
        else:
            camera = (self.ft_camera_entries[0]["field"].text().strip()
                      if self.ft_camera_entries else "")

        if not camera or not cmds.objExists(camera):
            self._confirm_dialog(
                "Render Preview",
                "Export Genie {}\n\n"
                "Please load a camera first.".format(TOOL_VERSION))
            return

        # Gather playblast settings from the UI
        raw_pb = self.pb_raw_playblast_cb.isChecked()
        custom_vt = self.pb_custom_vt_cb.isChecked()
        aa16 = self.pb_aa16_cb.isChecked()

        frame = int(cmds.currentTime(query=True))

        # Build tab-specific keyword arguments. far_clip is set below, once
        # the auto-fit has pushed the camera's far plane past the geo.
        scene_base, version_str, _ = self._export_naming()
        preview_tag = {TAB_CAMERA_TRACK: "cam", TAB_MATCHMOVE: "charMM",
                       TAB_FACE_TRACK: "KTHead"}.get(active_tab, "cam")
        shot_label = "{}_{}_{}".format(
            scene_base, preview_tag, version_str or "v01")
        pb_kwargs = dict(
            raw_playblast=raw_pb,
            render_raw_srgb=not custom_vt,
            msaa_16=aa16,
            png_mode=True,
            show_hud=False,
            shot_name=shot_label,
        )

        # Geo nodes the preview should consider for image-plane
        # depth + camera far clip auto-fit. Populated per tab below
        # so the preview matches the export handlers, which always
        # call _auto_fit_camera_far before playblasting.
        autofit_geo = []

        if active_tab == TAB_CAMERA_TRACK:
            wf_shader = self.pb_wireframe_shader_cb.isChecked()
            geo_roots = [
                e["field"].text().strip()
                for e in self.ct_geo_fields
                if e["field"].text().strip()]
            obj_tracks = [
                e["field"].text().strip()
                for e in self.ct_obj_track_entries
                if e["field"].text().strip()]
            autofit_geo = geo_roots + obj_tracks
            pb_kwargs.update(
                camera_track_mode=True,
                wireframe_shader=wf_shader,
                wireframe_shader_geo=geo_roots,
            )
        else:
            # Matchmove or Face Track
            chk_scale = self.pb_checker_scale_spin.value()
            chk_color = self.pb_checker_color_btn._color
            chk_opacity = self.pb_checker_opacity_spin.value()
            mb = self.pb_motion_blur_cb.isChecked()
            wf_overlay = self.pb_wireframe_overlay_cb.isChecked()
            wf_opacity = (
                self.pb_wireframe_opacity_spin.value() / 100.0)
            wf_color = self.pb_wireframe_color_btn._color
            if active_tab == TAB_MATCHMOVE:
                geo_roots = [
                    p["geo_field"].text().strip()
                    for p in self.mm_rig_geo_pairs
                    if p["geo_field"].text().strip()]
                static_geo = [
                    e["field"].text().strip()
                    for e in self.mm_static_geo_fields
                    if e["field"].text().strip()]
                autofit_geo = geo_roots + static_geo
                pb_kwargs.update(
                    matchmove_geo=geo_roots,
                    holdout_geo=static_geo,
                    motion_blur=mb,
                    composite_wireframe_overlay=wf_overlay,
                    composite_wireframe_geo=geo_roots,
                    composite_wireframe_opacity=wf_opacity,
                    composite_wireframe_color=wf_color,
                )
            else:
                face_meshes = [
                    e["field"].text().strip()
                    for e in self.ft_face_mesh_entries
                    if e["field"].text().strip()]
                autofit_geo = list(face_meshes)
                pb_kwargs.update(
                    face_track_mode=True,
                    matchmove_geo=face_meshes,
                    motion_blur=mb,
                    composite_wireframe_overlay=wf_overlay,
                    composite_wireframe_geo=face_meshes,
                    composite_wireframe_opacity=wf_opacity,
                    composite_wireframe_color=wf_color,
                )
            pb_kwargs.update(
                checker_scale=chk_scale,
                checker_color=chk_color,
                checker_opacity=chk_opacity,
            )
            # Provide composite temp paths so the preview renders
            # the full multi-pass composite (plate + checker +
            # matte) matching the actual export output.  Falls
            # back to single-pass if ffmpeg is not available.
            if Exporter._find_ffmpeg():
                # Clean up the previous preview's composite dir --
                # export_playblast only removes it on a successful
                # encode, so repeated preview clicks leaked temp dirs.
                if (self._last_preview_comp_tmp and os.path.isdir(
                        self._last_preview_comp_tmp)):
                    try:
                        shutil.rmtree(self._last_preview_comp_tmp)
                    except Exception:
                        pass
                _comp_tmp = _tf.mkdtemp(
                    prefix="ExportGenie_comp_")
                self._last_preview_comp_tmp = _comp_tmp
                pb_kwargs.update(
                    composite_plate_path=os.path.join(
                        _comp_tmp, "plate", "plate"),
                    composite_color_path=os.path.join(
                        _comp_tmp, "color", "color"),
                    composite_matte_path=os.path.join(
                        _comp_tmp, "matte", "matte"),
                    composite_tmp_dir=_comp_tmp,
                )

        # Clean up previous preview temp dir
        if self._last_preview_tmp and os.path.isdir(
                self._last_preview_tmp):
            try:
                shutil.rmtree(self._last_preview_tmp)
            except Exception:
                pass

        tmp_dir = _tf.mkdtemp(prefix="ExportGenie_preview_")
        self._last_preview_tmp = tmp_dir
        tmp_file = os.path.join(tmp_dir, "preview")

        # Disable button and show feedback while rendering
        for btn in self._preview_buttons:
            btn.setText("Rendering\u2026")
            btn.setEnabled(False)
        QApplication.processEvents()

        # The auto-fit below writes the camera's far clip and image
        # plane depth; record them so the preview leaves the artist's
        # scene as it found it.
        far_state = self._camera_far_state(camera)
        was_modified = cmds.file(query=True, modified=True)
        # The playblast color settings are scene attributes and the
        # preview may switch them to Raw (and leave them): if it does,
        # the scene really changed and must stay dirty.
        cm_state = self._playblast_color_state()
        try:
            # Match the export handlers: push the image plane behind the
            # farthest geo (and bump the camera far clip) so the preview
            # frame doesn't get occluded by the plate. Skipped if the
            # user hasn't configured any geo. The preview has no sky
            # dome, so the far clip only has to clear the geo.
            if autofit_geo:
                self._auto_fit_camera_far(
                    [camera], autofit_geo, frame, frame)
            pb_kwargs["far_clip"] = self._playblast_far_clip(camera)

            exporter = Exporter(
                self._log, keep_clip=self.pb_bypass_clip_cb.isChecked())
            result = exporter.export_playblast(
                tmp_file, camera, frame, frame, **pb_kwargs)
        except Exception as e:
            self._confirm_dialog(
                "Render Preview",
                "Render failed:\n{}".format(e))
            return
        finally:
            self._restore_camera_far_state(
                far_state,
                was_modified or self._playblast_color_state() != cm_state)
            for btn in self._preview_buttons:
                btn.setText("Render Preview")
                btn.setEnabled(True)

        if not result:
            self._confirm_dialog(
                "Render Preview",
                "Render did not produce output. "
                "See Script Editor for details.")
            return

        # Locate the rendered PNG and open in system viewer
        pngs = sorted(_glob.glob(os.path.join(tmp_dir, "*.png")))
        if not pngs:
            self._confirm_dialog(
                "Render Preview",
                "No image file was produced.")
            return

        png_path = pngs[0]
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", png_path])
            elif sys.platform == "win32":
                os.startfile(png_path)
            else:
                subprocess.Popen(["xdg-open", png_path])
        except Exception as e:
            self._confirm_dialog(
                "Render Preview",
                "Could not open image viewer:\n{}".format(e))

    # ------------------------------------------------------------------
    # Export Pipelines
    # ------------------------------------------------------------------

    def _export_camera_track(self):
        errors, warnings = self._validate_camera_track()
        if errors:
            for e in errors:
                self._log(e)
            self._confirm_dialog(
                "Export Errors",
                "Export Genie {}\n\n{}".format(
                    TOOL_VERSION, "\n\n".join(errors)))
            return

        if warnings:
            result = self._confirm_dialog(
                "Warnings",
                "Export Genie {}\n\n{}".format(
                    TOOL_VERSION, "\n\n".join(warnings)),
                ["Continue", "Cancel"])
            if result == "Cancel":
                self._log("Export cancelled by user.")
                return

        if not self._take_scene_snapshot():
            return

        original_sel = cmds.ls(selection=True)

        export_root = self.export_root_field.text().strip()
        cameras = []
        for entry in self.ct_camera_entries:
            c = entry["field"].text().strip()
            if c:
                cameras.append(c)
        geo_roots = []
        for entry in self.ct_geo_fields:
            g = entry["field"].text().strip()
            if g:
                geo_roots.append(g)
        obj_tracks = []
        for entry in self.ct_obj_track_entries:
            o = entry["field"].text().strip()
            if o:
                obj_tracks.append(o)
        do_ma = self.ct_ma_checkbox.isChecked()
        do_jsx = self.ct_jsx_checkbox.isChecked()
        do_fbx = self.ct_fbx_checkbox.isChecked()
        do_abc = self.ct_abc_checkbox.isChecked()
        do_usd = self.ct_usd_checkbox.isChecked()
        do_mov = self.ct_mov_checkbox.isChecked()
        do_array = self.ct_array_checkbox.isChecked()
        do_nk = self.ct_nk_checkbox.isChecked()
        stmap_undistort = (self.ct_stmap_undistort_field.text().strip()
                          if self.ct_stmap_undistort_field else "")
        stmap_redistort = (self.ct_stmap_redistort_field.text().strip()
                          if self.ct_stmap_redistort_field else "")
        stmaps_3de = bool(self.ct_stmap_3de_checkbox
                          and self.ct_stmap_3de_checkbox.isChecked())
        raw_plate = (self.ct_raw_plate_field.text().strip()
                     if self.ct_raw_plate_field else "")
        start_frame = self.start_frame_spin.value()
        end_frame = self.end_frame_spin.value()

        # Auto-fit each camera's far clip + image plane depth to the
        # farthest geo+tracked-object corner over the shot range, so
        # distant geometry isn't occluded by the image plane.
        self._auto_fit_camera_far(
            cameras, geo_roots + obj_tracks, start_frame, end_frame)

        scene_base, version_str, folder_name = self._export_naming()
        # Burn-in names the product, e.g. "SHOT_pl01_cam_v04".
        shot_label = "{}_cam_{}".format(scene_base, version_str)

        FolderManager.resolve_versioned_dir(
            export_root, scene_base, version_str)
        main_dir = os.path.join(export_root, folder_name)
        FolderManager.resolve_ae_dir(main_dir, scene_base, version_str)

        self._log("Exporting to: {}".format(main_dir))

        exporter = Exporter(
            self._log, keep_clip=self.pb_bypass_clip_cb.isChecked())
        results = {}
        all_paths = {}

        total_formats = sum(
            [do_ma, do_fbx, do_abc, do_usd, do_mov, do_array, do_nk])
        if do_jsx:
            total_formats += 2
        self._reset_progress(total_formats)

        # --- Prepare cameras: rename and bake each one ---
        # Renames, bakes, the sky dome and the plate re-fit all stay in
        # the scene until the snapshot restore in the finally below.
        primary_camera = None
        try:
            resolved_cameras = []
            for cam_orig in cameras:
                cam = cam_orig
                if cmds.objExists(cam):
                    short = cam.rsplit("|", 1)[-1].rsplit(
                        ":", 1)[-1]
                    # First camera becomes cam_main; extras keep
                    # their names so all exports include every camera.
                    if not resolved_cameras:
                        if short != "cam_main":
                            cam = cmds.rename(cam, "cam_main")
                    resolved_cameras.append(cam)
                elif not resolved_cameras and cmds.objExists("cam_main"):
                    resolved_cameras.append("cam_main")
                else:
                    self._log(
                        "Camera '{}' not found.".format(cam_orig))
            cameras = resolved_cameras
            primary_camera = cameras[0] if cameras else None

            # Bake Alembic-driven cameras
            for cam in cameras:
                if not cmds.objExists(cam):
                    continue
                cam_shapes = cmds.listRelatives(
                    cam, shapes=True, type="camera") or []
                # One query for all 9 TRS plugs with the type filter
                # applied by Maya.
                abc_nodes = set(cmds.listConnections(
                    ["{}.{}".format(cam, attr)
                     for attr in ("tx", "ty", "tz",
                                  "rx", "ry", "rz",
                                  "sx", "sy", "sz")],
                    source=True, destination=False,
                    type="AlembicNode") or [])
                for shp in cam_shapes:
                    abc_nodes.update(cmds.listConnections(
                        "{}.focalLength".format(shp),
                        source=True, destination=False,
                        type="AlembicNode") or [])
                if not abc_nodes:
                    continue
                sys.stderr.write(
                    "{} Baking Alembic camera '{}'...\n".format(
                        LOG_PREFIX, cam))
                trs = ["tx", "ty", "tz", "rx", "ry", "rz",
                       "sx", "sy", "sz"]
                Exporter._unlock_for_bake(
                    ["{}.{}".format(cam, a) for a in trs],
                    log_fn=self._log)
                cmds.bakeResults(
                    cam,
                    t=(int(start_frame), int(end_frame)),
                    at=trs, simulation=True,
                    preserveOutsideKeys=True)
                for shp in cam_shapes:
                    Exporter._unlock_for_bake(
                        "{}.focalLength".format(shp), log_fn=self._log)
                    cmds.bakeResults(
                        shp,
                        t=(int(start_frame), int(end_frame)),
                        at=["focalLength"], simulation=True,
                        preserveOutsideKeys=True)
                all_plugs = [
                    "{}.{}".format(cam, a) for a in trs]
                for shp in cam_shapes:
                    all_plugs.append(
                        "{}.focalLength".format(shp))
                for plug in all_plugs:
                    conns = cmds.listConnections(
                        plug, source=True, destination=False,
                        plugs=True,
                        skipConversionNodes=True) or []
                    for src_plug in conns:
                        src_node = src_plug.split(".")[0]
                        if cmds.nodeType(src_node).startswith(
                                "animCurve"):
                            continue
                        try:
                            cmds.disconnectAttr(src_plug, plug)
                        except Exception:
                            pass
                sys.stderr.write(
                    LOG_PREFIX + " Baked Alembic camera: {} "
                    "({} AlembicNode(s) disconnected).\n".format(
                        cam, len(abc_nodes)))

            # Extra cameras beyond the first are passed alongside
            # geo_roots so every export function includes them in its
            # selection.  The primary camera is the first entry and
            # gets passed via the dedicated ``camera`` parameter
            # (used for image-plane gathering, descendant checks, and
            # playblast look-through).
            # Bake Alembic-driven object tracks
            # Bake Alembic-driven object tracks.
            # The user selects a group; we need to bake every
            # descendant transform that is driven by an AlembicNode.
            for obj in obj_tracks:
                if not cmds.objExists(obj):
                    continue
                # Collect the group itself plus all descendant
                # transforms
                descendants = cmds.listRelatives(
                    obj, allDescendents=True,
                    type="transform", fullPath=True) or []
                nodes_to_check = [obj] + descendants

                nodes_to_bake = []
                trs = ["tx", "ty", "tz", "rx", "ry", "rz",
                       "sx", "sy", "sz"]
                for node in nodes_to_check:
                    # Bake any node whose TRS is driven by
                    # something other than animCurves (Alembic,
                    # constraints, expressions, etc.).  One query
                    # for all 9 plugs; classify the connections in
                    # a single batched ls instead of per-node
                    # nodeType calls.
                    try:
                        conns = cmds.listConnections(
                            ["{}.{}".format(node, attr)
                             for attr in trs],
                            source=True,
                            destination=False) or []
                    except Exception:
                        conns = []
                    if conns:
                        anim_curves = set(cmds.ls(
                            conns, type="animCurve") or [])
                        if any(cn not in anim_curves
                               for cn in conns):
                            nodes_to_bake.append(node)

                if not nodes_to_bake:
                    continue

                self._log(
                    "Baking object track '{}' "
                    "({} node(s))...".format(
                        obj, len(nodes_to_bake)))

                # One batched bake per group -- simulation=True plays
                # the timeline once per bakeResults call, not once
                # per node (unlock + bake + Alembic disconnect all
                # handled by the helper).
                Exporter._bake_transform_curves(
                    nodes_to_bake,
                    int(start_frame), int(end_frame),
                    log_fn=self._log)

                sys.stderr.write(
                    LOG_PREFIX + " Baked object track: {} "
                    "({} transform(s)).\n".format(
                        obj, len(nodes_to_bake)))

            extra_cameras = cameras[1:]
            # Exclude nodes hidden via display layers
            geo_roots = Exporter._filter_hidden_layers(geo_roots)
            obj_tracks = Exporter._filter_hidden_layers(obj_tracks)
            export_geo = extra_cameras + obj_tracks + geo_roots

            # Build (or reuse the artist's) sky dome backdrop. A dome we
            # create is appended to the export geo so it persists in every
            # export; it is hidden from the witness (qc) render. With
            # "Include Skydome" off we neither build one nor ask the user
            # about ambiguously named nodes -- definite domes are still
            # hidden from the qc render by name.
            confirmed_domes = []
            if self.ct_skydome_checkbox.isChecked():
                artist_domes, confirmed_domes = self._resolve_skydomes()
                skydome = self._prepare_skydome(
                    geo_roots + obj_tracks, primary_camera,
                    start_frame, end_frame, artist_domes)
                if skydome:
                    export_geo = export_geo + [skydome]
            else:
                self._note_stale_eg_skydome()

            if do_jsx:
                # Tracker groups stay in: export_jsx turns a "nulls"
                # group's locators into AE nulls and skips "chisels".
                geo_children = self._jsx_geo_children(
                    geo_roots + obj_tracks, cameras)

                ae_paths = FolderManager.build_ae_export_paths(
                    export_root, scene_base, version_str, geo_children,
                    folder_name=folder_name)
                FolderManager.ensure_ae_directories(ae_paths)
                all_paths["jsx"] = ae_paths["jsx"]
                self._advance_progress()

                self._log("Exporting JSX + OBJ...")
                results["jsx"] = exporter.export_jsx(
                    ae_paths["jsx"], ae_paths["obj"],
                    primary_camera,
                    geo_children, start_frame, end_frame,
                    stmap_undistort, stmap_redistort,
                    raw_plate)
                self._log_result("JSX + OBJ", results["jsx"])
                self._advance_progress()

            if do_ma:
                paths = FolderManager.build_export_paths(
                    export_root, scene_base, version_str, tag="cam",
                    folder_name=folder_name)
                FolderManager.ensure_directories({"ma": paths["ma"]})
                all_paths["ma"] = paths["ma"]
                self._log("Exporting MA...")
                results["ma"] = exporter.export_ma(
                    paths["ma"], primary_camera,
                    export_geo, [], [],
                    start_frame=start_frame, end_frame=end_frame)
                self._log_result("MA", results["ma"])
                self._advance_progress()

            if do_fbx:
                paths = FolderManager.build_export_paths(
                    export_root, scene_base, version_str, tag="cam",
                    folder_name=folder_name)
                FolderManager.ensure_directories({"fbx": paths["fbx"]})
                all_paths["fbx"] = paths["fbx"]
                self._log("Exporting FBX...")
                results["fbx"] = exporter.export_fbx(
                    paths["fbx"], primary_camera,
                    export_geo, [], [],
                    start_frame, end_frame)
                self._log_result("FBX", results["fbx"])
                self._advance_progress()

            if do_abc:
                paths = FolderManager.build_export_paths(
                    export_root, scene_base, version_str, tag="cam",
                    folder_name=folder_name)
                FolderManager.ensure_directories({"abc": paths["abc"]})
                all_paths["abc"] = paths["abc"]
                self._log("Exporting ABC...")
                results["abc"] = exporter.export_abc(
                    paths["abc"], primary_camera,
                    export_geo, [],
                    start_frame, end_frame,
                    strip_namespaces=True)
                self._log_result("ABC", results["abc"])
                self._advance_progress()

            if do_usd:
                paths = FolderManager.build_export_paths(
                    export_root, scene_base, version_str, tag="cam",
                    folder_name=folder_name)
                FolderManager.ensure_directories({"usd": paths["usd"]})
                all_paths["usd"] = paths["usd"]
                self._log("Exporting USD...")
                results["usd"] = exporter.export_usd(
                    paths["usd"], primary_camera,
                    export_geo, [],
                    start_frame, end_frame)
                self._log_result("USD", results["usd"])
                self._advance_progress()

            if do_mov:
                paths = FolderManager.build_export_paths(
                    export_root, scene_base, version_str, tag="cam",
                    folder_name=folder_name)
                png_mode = False
                mp4_mode = True
                if not Exporter._find_ffmpeg():
                    self._log(
                        "Playblast skipped -- ffmpeg not found.")
                    results["mov"] = False
                else:
                    if mp4_mode:
                        pb_path = paths["mp4_tmp_file"]
                        if not os.path.exists(paths["mp4_tmp_dir"]):
                            os.makedirs(paths["mp4_tmp_dir"])
                        all_paths["mov"] = paths["mp4"]
                    elif png_mode:
                        pb_path = paths["png_file"]
                        if not os.path.exists(paths["png_dir"]):
                            os.makedirs(paths["png_dir"])
                        all_paths["mov"] = paths["png_dir"]
                    else:
                        pb_path = paths["mov"]
                        FolderManager.ensure_directories(
                            {"mov": paths["mov"]})
                        all_paths["mov"] = paths["mov"]
                    self._log("Exporting Playblast...")
                    raw_pb = self.pb_raw_playblast_cb.isChecked()
                    custom_vt = self.pb_custom_vt_cb.isChecked()
                    wf_shader = self.pb_wireframe_shader_cb.isChecked()
                    aa16 = self.pb_aa16_cb.isChecked()
                    far_clip = self._playblast_far_clip(primary_camera)
                    show_hud = self.pb_hud_overlay_cb.isChecked()
                    results["mov"] = exporter.export_playblast(
                        pb_path, primary_camera,
                        start_frame, end_frame,
                        camera_track_mode=True,
                        raw_playblast=raw_pb,
                        render_raw_srgb=not custom_vt,
                        wireframe_shader=wf_shader,
                        wireframe_shader_geo=geo_roots,
                        msaa_16=aa16, far_clip=far_clip,
                        png_mode=png_mode, mp4_mode=mp4_mode,
                        mp4_output=paths.get("mp4"),
                        show_hud=show_hud,
                        shot_name=shot_label)
                    self._log_result("Playblast", results["mov"])

                    # Witness pass -- a second, HUD-less .mp4 from a
                    # locked-off side camera. Runs AFTER the main
                    # playblast so the measuring stick and grid it creates
                    # cannot leak into that render.
                    results["witness"] = (
                        exporter.export_witness_playblast(
                            paths["mp4_witness"],
                            paths["mp4_witness_tmp_file"],
                            primary_camera,
                            start_frame, end_frame,
                            geo_nodes=geo_roots + obj_tracks,
                            hide_domes=confirmed_domes,
                            shot_name=shot_label,
                            standoff_geo_keywords=(
                                WITNESS_STANDOFF_GEO_KEYWORDS),
                            auto_place=(
                                self.pb_auto_qc_cam_cb.isChecked())))
                    if results["witness"]:
                        all_paths["witness"] = paths["mp4_witness"]
                    self._log_result("Witness Playblast",
                                     results["witness"])
                self._advance_progress()
            if do_array:
                paths = FolderManager.build_export_paths(
                    export_root, scene_base, version_str, tag="cam",
                    folder_name=folder_name)
                FolderManager.ensure_directories(
                    {"mp4_array": paths["mp4_array"]})
                self._log("Exporting Array Cam playblast...")
                results["array"] = exporter.export_array_playblast(
                    paths["mp4_array"], paths["mp4_array_tmp_file"],
                    primary_camera, start_frame, end_frame,
                    shot_name=shot_label,
                    geo_nodes=geo_roots + obj_tracks,
                    hide_domes=confirmed_domes)
                if results["array"]:
                    all_paths["array"] = paths["mp4_array"]
                self._log_result("Array Cam Playblast", results["array"])
                self._advance_progress()
            if do_nk:
                paths = FolderManager.build_export_paths(
                    export_root, scene_base, version_str, tag="cam",
                    folder_name=folder_name)
                nk_path = paths["nk"]
                # With STMaps, the camera image plane is the
                # undistorted plate. Without STMaps, the image
                # plane IS the raw plate (no separate UD step).
                # Maya's `.imageName` always stores the currently
                # displayed concrete frame (sequence playback is
                # driven separately by `useFrameExtension`), so
                # for the .nk Read knob we swap the trailing frame
                # number out for `####` to get a proper Nuke
                # sequence pattern. The artist-supplied raw_plate
                # is trusted to already be in pattern form.
                image_plane_concrete = (
                    Exporter._get_image_plane_path(primary_camera)
                    or "")
                if image_plane_concrete:
                    ip_dir = os.path.dirname(image_plane_concrete)
                    ip_base = os.path.basename(image_plane_concrete)
                    m = re.match(
                        r"^(.+?)([._])(\d+)(\.[A-Za-z0-9]+)$",
                        ip_base)
                    if m:
                        stem, sep, digits, ext = m.groups()
                        ip_seq_base = (stem + sep
                                       + ("#" * len(digits))
                                       + ext)
                        image_plane = os.path.join(
                            ip_dir, ip_seq_base) if ip_dir \
                            else ip_seq_base
                    else:
                        image_plane = image_plane_concrete
                else:
                    image_plane = ""
                have_stmaps = bool(
                    stmap_undistort and stmap_redistort)
                template_path = _nk_template_path(
                    have_stmaps=have_stmaps)
                self._log("Exporting Nuke .nk...")
                if have_stmaps:
                    raw_for_nk = raw_plate or ""
                    ud_for_nk = image_plane
                else:
                    raw_for_nk = raw_plate or image_plane
                    ud_for_nk = ""
                # Per-asset dims for the .nk Reads/Reformats.
                #  - ud_dims = camera image plane resolution.
                #    With STMaps that's the undistorted plate; without
                #    STMaps that IS the raw plate.
                #  - raw_dims = preferred from sniffing whatever EXR
                #    we plan to wire into the raw_plate Read; if the
                #    sniff fails, fall back per workflow:
                #      * have_stmaps  -> size-class rule (raw is HD
                #        or 4K UHD on this show, ud may be larger
                #        because of the undistort margin)
                #      * no STMaps    -> raw == ud (same image)
                # Working resolution for the .nk's project format:
                #  - STMap workflow    -> raw plate dims
                #  - No-STMap workflow -> ud_plate (image plane) dims
                ud_dims = Exporter._get_image_plane_resolution(
                    primary_camera)
                # Sniff the raw EXR for dims. If raw_for_nk is the
                # IP-derived `####` pattern, sniff the original
                # concrete frame instead -- _read_exr_dimensions
                # needs a real file on disk, not a token.
                raw_sniff_path = raw_for_nk
                if (raw_for_nk
                        and raw_for_nk == image_plane
                        and image_plane_concrete):
                    raw_sniff_path = image_plane_concrete
                raw_dims = None
                if raw_sniff_path:
                    raw_dims = Exporter._read_exr_dimensions(
                        raw_sniff_path)
                if raw_dims is None and ud_dims:
                    if have_stmaps:
                        ud_w = int(ud_dims[0])
                        if ud_w >= 3840:
                            raw_dims = (3840, 2160)
                        elif ud_w >= 1920:
                            raw_dims = (1920, 1080)
                        else:
                            raw_dims = ud_dims
                    else:
                        raw_dims = ud_dims
                if have_stmaps:
                    root_dims = raw_dims or ud_dims
                else:
                    root_dims = ud_dims or raw_dims
                plate_w = plate_h = None
                if root_dims:
                    plate_w, plate_h = root_dims
                FolderManager.ensure_directories({"nk": nk_path})
                # Reference the standard playblast and alembic
                # filenames whether or not they were exported this
                # run -- if the artist re-exports those formats
                # later (or one already exists in the folder), the
                # .nk picks them up automatically via the relative
                # path.
                # Build the alembic ReadGeo2's scene_view items
                # from the geo we just exported so the .nk renders
                # the geometry without a manual reload. Prefer reading
                # the .abc archive directly (matches what Nuke sees);
                # fall back to the Maya DAG if the Alembic Python
                # module isn't importable.
                abc_geo_paths = []
                abc_for_walk = paths.get("abc", "")
                if abc_for_walk and os.path.isfile(abc_for_walk):
                    abc_geo_paths = Exporter._read_alembic_mesh_paths(
                        abc_for_walk)
                if not abc_geo_paths:
                    abc_geo_paths = Exporter._alembic_geo_paths_for_nk(
                        geo_roots + obj_tracks)
                self._log(
                    "Nuke ReadGeo2 scene_view items: {}".format(
                        len(abc_geo_paths)))
                results["nk"] = exporter.export_nk(
                    nk_path, template_path,
                    raw_plate=raw_for_nk,
                    ud_plate=ud_for_nk,
                    stmap_undistort=stmap_undistort or "",
                    stmap_redistort=stmap_redistort or "",
                    alembic=paths.get("abc", ""),
                    playblast=paths.get("mp4") or paths.get("mov") or "",
                    start_frame=start_frame, end_frame=end_frame,
                    plate_width=plate_w, plate_height=plate_h,
                    raw_plate_dims=raw_dims,
                    ud_plate_dims=ud_dims,
                    alembic_geo_paths=abc_geo_paths,
                    stmaps_3de=stmaps_3de)
                if results["nk"]:
                    all_paths["nk"] = nk_path
                self._log_result("Nuke", results["nk"])
                self._advance_progress()
        finally:
            self._restore_scene_snapshot()

        self._finish_export(results, all_paths, original_sel)

    def _export_matchmove(self):
        errors, warnings = self._validate_matchmove()
        if errors:
            for e in errors:
                self._log(e)
            self._confirm_dialog(
                "Export Errors",
                "Export Genie {}\n\n{}".format(
                    TOOL_VERSION, "\n\n".join(errors)))
            return

        if warnings:
            result = self._confirm_dialog(
                "Warnings",
                "Export Genie {}\n\n{}".format(
                    TOOL_VERSION, "\n\n".join(warnings)),
                ["Continue", "Cancel"])
            if result == "Cancel":
                self._log("Export cancelled by user.")
                return

        if not self._take_scene_snapshot():
            return

        original_sel = cmds.ls(selection=True)

        export_root = self.export_root_field.text().strip()
        camera = (self.mm_camera_entries[0]["field"].text().strip()
                  if self.mm_camera_entries else "")
        proxy_geos = []
        for entry in self.mm_static_geo_fields:
            pg = entry["field"].text().strip()
            if pg:
                proxy_geos.append(pg)
        rig_roots = []
        geo_roots = []
        for pair in self.mm_rig_geo_pairs:
            r = pair["rig_field"].text().strip()
            g = pair["geo_field"].text().strip()
            if r:
                rig_roots.append(r)
            if g:
                geo_roots.append(g)
        # Exclude nodes hidden via display layers
        geo_roots = Exporter._filter_hidden_layers(geo_roots)
        rig_roots = Exporter._filter_hidden_layers(rig_roots)
        proxy_geos = Exporter._filter_hidden_layers(proxy_geos)

        do_ma = self.mm_ma_checkbox.isChecked()
        do_fbx = self.mm_fbx_checkbox.isChecked()
        do_abc = self.mm_abc_checkbox.isChecked()
        do_usd = False  # USD temporarily disabled for matchmove
        do_mov = self.mm_mov_checkbox.isChecked()
        start_frame = self.start_frame_spin.value()
        end_frame = self.end_frame_spin.value()

        # Auto-fit camera far clip + image plane depth to scene extent.
        self._auto_fit_camera_far(
            [camera] if camera else [],
            geo_roots + rig_roots + proxy_geos,
            start_frame, end_frame)

        # No sky dome here. Matchmove ignores domes completely: it never
        # builds one, never asks about ambiguously named nodes, and never
        # touches one the artist made -- the backdrop is a Camera Track
        # concern only. A dome left in the scene is not exported (it is
        # only ever in the export selection if the artist picked it) and
        # cannot reach either playblast: the main render isolates the
        # assigned geo, and the witness (qc) render hides domes by name.

        tpose_start = start_frame
        if self.tpose_checkbox.isChecked():
            tpose_frame = self.tpose_frame_spin.value()
            if tpose_frame >= start_frame:
                self._log(
                    "Warning: T-pose frame {} is not before start "
                    "frame {} -- T-pose will not be distinct.".format(
                        tpose_frame, start_frame))
            tpose_start = min(start_frame, tpose_frame)

        scene_base, version_str, folder_name = self._export_naming()
        # Burn-in names the product, e.g. "SHOT_pl01_charMM_v04".
        shot_label = "{}_charMM_{}".format(scene_base, version_str)

        FolderManager.resolve_versioned_dir(
            export_root, scene_base, version_str)

        paths = FolderManager.build_export_paths(
            export_root, scene_base, version_str, tag="charMM",
            folder_name=folder_name)
        FolderManager.ensure_directories(
            {k: v for k, v in paths.items()
             if k not in ("png_dir", "png_file",
                          "mp4_tmp_dir", "mp4_tmp_file",
                          "composite_tmp", "composite_plate",
                          "composite_color", "composite_matte",
                          "composite_crown", "mp4_array_tmp_file",
                          "mp4_witness_tmp_file")})


        dir_path = os.path.dirname(
            paths.get("ma", paths.get("fbx", "")))
        self._log("Exporting to: {}".format(dir_path))

        exporter = Exporter(
            self._log, keep_clip=self.pb_bypass_clip_cb.isChecked())
        results = {}

        total_formats = sum([do_ma, do_fbx, do_abc, do_usd, do_mov])
        self._reset_progress(total_formats)

        # The rename, the camera bake and the FBX prep all stay in the
        # scene until the snapshot restore in the finally below.
        try:
            if camera:
                if cmds.objExists(camera):
                    short = camera.rsplit("|", 1)[-1].rsplit(
                        ":", 1)[-1]
                    if short == "cam_main":
                        # Already named correctly  -- no rename
                        pass
                    else:
                        camera = cmds.rename(camera, "cam_main")
                elif cmds.objExists("cam_main"):
                    camera = "cam_main"
                else:
                    self._log("Camera not found. See Script Editor.")
                    camera = None

            # Detect Alembic-driven camera and bake before exports
            # so that ABC/playblast get valid camera animation even
            # if the source .abc file is missing or on another drive.
            if camera and cmds.objExists(camera):
                cam_shapes = cmds.listRelatives(
                    camera, shapes=True, type="camera") or []
                # One query for all 9 TRS plugs with the type filter
                # applied by Maya.
                abc_nodes = set(cmds.listConnections(
                    ["{}.{}".format(camera, attr)
                     for attr in ("tx", "ty", "tz",
                                  "rx", "ry", "rz",
                                  "sx", "sy", "sz")],
                    source=True, destination=False,
                    type="AlembicNode") or [])
                for shp in cam_shapes:
                    abc_nodes.update(cmds.listConnections(
                        "{}.focalLength".format(shp),
                        source=True, destination=False,
                        type="AlembicNode") or [])
                if abc_nodes:
                    sys.stderr.write(
                        "{} Baking Alembic camera...\n".format(LOG_PREFIX))
                    trs = ["tx", "ty", "tz", "rx", "ry", "rz",
                           "sx", "sy", "sz"]
                    Exporter._unlock_for_bake(
                        ["{}.{}".format(camera, a) for a in trs],
                        log_fn=self._log)
                    cmds.bakeResults(
                        camera,
                        t=(int(start_frame), int(end_frame)),
                        at=trs,
                        simulation=True,
                        preserveOutsideKeys=True,
                    )
                    for shp in cam_shapes:
                        Exporter._unlock_for_bake(
                            "{}.focalLength".format(shp),
                            log_fn=self._log)
                        cmds.bakeResults(
                            shp,
                            t=(int(start_frame), int(end_frame)),
                            at=["focalLength"],
                            simulation=True,
                            preserveOutsideKeys=True,
                        )
                    # Disconnect Alembic sources (keep baked
                    # animCurves)
                    all_plugs = ["{}.{}".format(camera, a)
                                 for a in trs]
                    for shp in cam_shapes:
                        all_plugs.append(
                            "{}.focalLength".format(shp))
                    for plug in all_plugs:
                        conns = cmds.listConnections(
                            plug, source=True, destination=False,
                            plugs=True,
                            skipConversionNodes=True) or []
                        for src_plug in conns:
                            src_node = src_plug.split(".")[0]
                            if cmds.nodeType(src_node).startswith(
                                    "animCurve"):
                                continue
                            try:
                                cmds.disconnectAttr(
                                    src_plug, plug)
                            except Exception:
                                pass
                    sys.stderr.write(
                        LOG_PREFIX + " Baked Alembic camera: {} "
                        "({} AlembicNode(s) disconnected).\n"
                        .format(camera, len(abc_nodes)))

            # Unlock any locked locators in the export groups so that
            # FBX/ABC exporters can bake and export their transforms.
            _all_export_roots = geo_roots + rig_roots + proxy_geos
            if camera and cmds.objExists(camera):
                _all_export_roots.append(camera)
            _lock_attrs = [
                "tx", "ty", "tz", "rx", "ry", "rz",
                "sx", "sy", "sz"]
            for root in _all_export_roots:
                if not root or not cmds.objExists(root):
                    continue
                # Ask for locator shapes directly instead of probing
                # every descendant (shapes included) for locator
                # children.
                loc_shapes_all = cmds.listRelatives(
                    root, allDescendents=True, type="locator",
                    fullPath=True) or []
                loc_xforms = []
                seen_loc = set()
                for shp in loc_shapes_all:
                    xf = shp.rsplit("|", 1)[0]
                    if xf and xf not in seen_loc:
                        seen_loc.add(xf)
                        loc_xforms.append(xf)
                # The root itself may be a locator transform.
                root_long = (cmds.ls(root, long=True) or [root])[0]
                if (root_long not in seen_loc
                        and cmds.listRelatives(
                            root_long, shapes=True,
                            type="locator")):
                    loc_xforms.append(root_long)
                for node in loc_xforms:
                    for attr in _lock_attrs:
                        plug = "{}.{}".format(node, attr)
                        try:
                            if cmds.getAttr(plug, lock=True):
                                cmds.setAttr(plug, lock=False)
                        except Exception:
                            pass

            # Delete history and freeze transforms on static/proxy
            # geo for MA/ABC/USD so the exported files have clean,
            # history-free shapes on identity root transforms.
            # Wrapped in its own undo chunk so the playblast and FBX
            # that follow see the scene unfrozen; FBX freezes again in
            # its own prep. If undo is off this is harmless (freezing
            # keeps world positions) and the snapshot restore at the end
            # puts the artist's scene back either way.
            freeze_chunk_open = False
            try:
                if proxy_geos and (do_ma or do_abc or do_usd):
                    cmds.undoInfo(openChunk=True)
                    freeze_chunk_open = True
                    n = Exporter._prep_static_geo_for_export(
                        proxy_geos)
                    if n:
                        self._log(
                            "Cleaned {} static geo "
                            "(history + transforms).".format(n))

                if do_ma:
                    self._log("Exporting MA...")
                    results["ma"] = exporter.export_ma(
                        paths["ma"], camera, geo_roots, rig_roots,
                        proxy_geos,
                        start_frame=start_frame, end_frame=end_frame)
                    self._log_result("MA", results["ma"])
                    self._advance_progress()

                if do_abc:
                    self._log("Exporting ABC...")
                    results["abc"] = exporter.export_abc(
                        paths["abc"], camera, geo_roots, proxy_geos,
                        tpose_start, end_frame, rig_roots=rig_roots)
                    self._log_result("ABC", results["abc"])
                    self._advance_progress()

                if do_usd:
                    self._log("Exporting USD...")
                    results["usd"] = exporter.export_usd(
                        paths["usd"], camera, geo_roots, proxy_geos,
                        tpose_start, end_frame, rig_roots=rig_roots)
                    self._log_result("USD", results["usd"])
                    self._advance_progress()
            finally:
                if freeze_chunk_open:
                    try:
                        cmds.undoInfo(closeChunk=True)
                        cmds.undo()
                    except Exception:
                        self._log(
                            "Undo static geo freeze failed. "
                            "See Script Editor.")

            if do_mov:
                png_mode = False
                mp4_mode = True
                if not Exporter._find_ffmpeg():
                    self._log(
                        "Playblast skipped -- ffmpeg not found.")
                    results["mov"] = False
                else:
                    if mp4_mode:
                        pb_path = paths["mp4_tmp_file"]
                        if not os.path.exists(paths["mp4_tmp_dir"]):
                            os.makedirs(paths["mp4_tmp_dir"])
                    elif png_mode:
                        pb_path = paths["png_file"]
                        if not os.path.exists(paths["png_dir"]):
                            os.makedirs(paths["png_dir"])
                    else:
                        pb_path = paths["mov"]
                    self._log("Exporting Playblast...")
                    raw_pb = self.pb_raw_playblast_cb.isChecked()
                    custom_vt = self.pb_custom_vt_cb.isChecked()
                    chk_scale = self.pb_checker_scale_spin.value()
                    chk_color = self.pb_checker_color_btn._color
                    chk_opacity = self.pb_checker_opacity_spin.value()
                    aa16 = self.pb_aa16_cb.isChecked()
                    mb = self.pb_motion_blur_cb.isChecked()
                    far_clip = self._playblast_far_clip(camera)
                    show_hud = self.pb_hud_overlay_cb.isChecked()
                    wf_overlay = (
                        self.pb_wireframe_overlay_cb.isChecked())
                    wf_opacity = (
                        self.pb_wireframe_opacity_spin.value() / 100.0)
                    wf_color = self.pb_wireframe_color_btn._color
                    # Static geo joins the character in the main
                    # playblast as a useBackground holdout.
                    holdout_geo = list(proxy_geos)
                    results["mov"] = exporter.export_playblast(
                        pb_path, camera, start_frame, end_frame,
                        matchmove_geo=geo_roots,
                        holdout_geo=holdout_geo,
                        rig_roots=rig_roots,
                        checker_scale=chk_scale,
                        checker_color=chk_color,
                        checker_opacity=chk_opacity,
                        raw_playblast=raw_pb,
                        render_raw_srgb=not custom_vt,
                        msaa_16=aa16, motion_blur=mb,
                        far_clip=far_clip,
                        png_mode=png_mode, mp4_mode=mp4_mode,
                        mp4_output=paths.get("mp4"),
                        show_hud=show_hud,
                        composite_plate_path=paths.get(
                            "composite_plate"),
                        composite_color_path=paths.get(
                            "composite_color"),
                        composite_matte_path=paths.get(
                            "composite_matte"),
                        composite_tmp_dir=paths.get(
                            "composite_tmp"),
                        composite_wireframe_overlay=wf_overlay,
                        composite_wireframe_geo=geo_roots,
                        composite_wireframe_opacity=wf_opacity,
                        composite_wireframe_color=wf_color,
                        shot_name=shot_label)
                    self._log_result("Playblast", results["mov"])

                    # Witness pass -- a second, HUD-less .mp4 from a
                    # locked-off side camera. Runs AFTER the main
                    # playblast so the measuring stick and grid it creates
                    # cannot leak into that render.
                    results["witness"] = (
                        exporter.export_witness_playblast(
                            paths["mp4_witness"],
                            paths["mp4_witness_tmp_file"],
                            camera,
                            start_frame, end_frame,
                            # QC framing distance is driven by the rig geo
                            # plus the main camera path only -- other geo
                            # still renders but does not push the standoff.
                            geo_nodes=rig_roots,
                            shot_name=shot_label,
                            auto_place=(
                                self.pb_auto_qc_cam_cb.isChecked())))
                    self._log_result("Witness Playblast",
                                     results["witness"])
                self._advance_progress()

            # FBX is last  -- its prep is destructive (bake, import
            # refs, strip namespaces, freeze) and nothing after it
            # needs the scene, so it runs on the live scene and the
            # snapshot restore in the finally below puts it all back.
            if do_fbx:
                self._log("Exporting FBX...")
                try:
                    # Destructive prep on the live scene
                    vertex_anim_set = \
                        exporter.detect_vertex_anim_meshes(
                            geo_roots, tpose_start, end_frame)
                    has_vertex_anim = bool(vertex_anim_set)
                    if has_vertex_anim:
                        sys.stderr.write(
                            LOG_PREFIX + " Detected {} vertex-"
                            "animated mesh(es) in Mesh "
                            "Group.\n".format(
                                len(vertex_anim_set)))

                    exporter.prep_for_ue5_fbx_export(
                        geo_roots, rig_roots,
                        tpose_start, end_frame,
                        camera=camera,
                        skip_mesh_xforms=vertex_anim_set)

                    def _resolve_name(name):
                        if not name:
                            return name
                        long_names = cmds.ls(name, long=True)
                        if long_names:
                            return long_names[0]
                        short = name.rsplit(":", 1)[-1]
                        long_names = cmds.ls(
                            short, long=True)
                        if len(long_names) == 1:
                            return long_names[0]
                        if long_names:
                            stripped_tail = "/".join(
                                seg.rsplit(":", 1)[-1]
                                for seg in name.split("|")
                                if seg)
                            for ln in long_names:
                                ln_tail = "/".join(
                                    seg for seg in
                                    ln.split("|") if seg)
                                if ln_tail.endswith(
                                        stripped_tail):
                                    return ln
                            return long_names[0]
                        return name

                    base_meshes = []
                    if has_vertex_anim:
                        self._log(
                            "Converting vertex animation...")
                        for old_long in list(vertex_anim_set):
                            resolved = _resolve_name(old_long)
                            conv = \
                                exporter.convert_abc_to_blendshape(
                                    resolved, tpose_start,
                                    end_frame)
                            base_meshes.append(
                                conv["base_mesh"])

                    fbx_geo = [_resolve_name(g)
                               for g in geo_roots]
                    fbx_rigs = [_resolve_name(r)
                                for r in rig_roots]
                    fbx_proxies = [_resolve_name(p)
                                   for p in proxy_geos]
                    fbx_cam = (_resolve_name(camera)
                               if camera else camera)
                    # Delete history and freeze static geo so the
                    # FBX has clean shapes on identity roots.  Scene
                    # state is reverted by the snapshot restore.
                    if fbx_proxies:
                        n_frozen = \
                            Exporter._prep_static_geo_for_export(
                                fbx_proxies)
                        if n_frozen:
                            self._log(
                                "Cleaned {} static geo "
                                "(history + transforms)."
                                .format(n_frozen))
                    results["fbx"] = exporter.export_fbx(
                        paths["fbx"], fbx_cam, fbx_geo,
                        fbx_rigs, fbx_proxies,
                        tpose_start, end_frame,
                        export_input_connections=has_vertex_anim,
                    )
                except Exception as exc:
                    self._log(
                        "FBX export failed. See Script Editor.")
                    sys.stderr.write(
                        LOG_PREFIX + " FBX error: "
                        "{}\n".format(exc))
                    results["fbx"] = False
                self._log_result("FBX", results.get("fbx", False))
                self._advance_progress()

        finally:
            self._restore_scene_snapshot()

        self._finish_export(results, paths, original_sel)

    def _export_face_track(self):
        errors, warnings = self._validate_face_track()
        if errors:
            for e in errors:
                self._log(e)
            self._confirm_dialog(
                "Export Errors",
                "Export Genie {}\n\n{}".format(
                    TOOL_VERSION, "\n\n".join(errors)))
            return

        if warnings:
            result = self._confirm_dialog(
                "Warnings",
                "Export Genie {}\n\n{}".format(
                    TOOL_VERSION, "\n\n".join(warnings)),
                ["Continue", "Cancel"])
            if result == "Cancel":
                self._log("Export cancelled by user.")
                return

        if not self._take_scene_snapshot():
            return

        original_sel = cmds.ls(selection=True)

        export_root = self.export_root_field.text().strip()
        camera = (self.ft_camera_entries[0]["field"].text().strip()
                  if self.ft_camera_entries else "")
        static_geo_list = [
            e["field"].text().strip()
            for e in self.ft_static_geo_entries
            if e["field"].text().strip()]
        static_geo = static_geo_list[0] if static_geo_list else ""
        face_meshes = []
        for entry in self.ft_face_mesh_entries:
            fm = entry["field"].text().strip()
            if fm:
                face_meshes.append(fm)
        # Exclude nodes hidden via display layers
        face_meshes = Exporter._filter_hidden_layers(face_meshes)
        if static_geo and Exporter._is_in_hidden_display_layer(static_geo):
            static_geo = ""
        # ABC ships the head track together with the whole set, so it is
        # the one format that uses EVERY Static Geo entry rather than
        # just the first. Set geo reaches the scene three ways -- inside
        # the imported cache, built by the artist, or from a prior camera
        # track -- and all three are just picked nodes by the time we get
        # here.
        set_geos = Exporter._filter_hidden_layers(static_geo_list)

        do_ma = self.ft_ma_checkbox.isChecked()
        do_fbx = self.ft_fbx_checkbox.isChecked()
        do_abc = self.ft_abc_checkbox.isChecked()
        do_usd = self.ft_usd_checkbox.isChecked()
        do_mov = self.ft_mov_checkbox.isChecked()
        start_frame = self.start_frame_spin.value()
        end_frame = self.end_frame_spin.value()

        # Auto-fit camera far clip + image plane depth to scene extent.
        ft_geo_for_far = list(face_meshes)
        if static_geo:
            ft_geo_for_far.append(static_geo)
        self._auto_fit_camera_far(
            [camera] if camera else [], ft_geo_for_far,
            start_frame, end_frame)

        scene_base, version_str, folder_name = self._export_naming()
        # Burn-in names the product, e.g. "SHOT_pl01_KTHead_v04".
        shot_label = "{}_KTHead_{}".format(scene_base, version_str)

        FolderManager.resolve_versioned_dir(
            export_root, scene_base, version_str)

        paths = FolderManager.build_export_paths(
            export_root, scene_base, version_str, tag="KTHead",
            folder_name=folder_name)
        FolderManager.ensure_directories(
            {k: v for k, v in paths.items()
             if k not in ("png_dir", "png_file",
                          "mp4_tmp_dir", "mp4_tmp_file",
                          "composite_tmp", "composite_plate",
                          "composite_color", "composite_matte",
                          "composite_crown", "mp4_array_tmp_file",
                          "mp4_witness_tmp_file")})


        dir_path = os.path.dirname(
            paths.get("ma", paths.get("fbx", "")))
        self._log("Exporting to: {}".format(dir_path))

        exporter = Exporter(
            self._log, keep_clip=self.pb_bypass_clip_cb.isChecked())
        results = {}

        total_formats = sum([do_ma, do_fbx, do_abc, do_usd, do_mov])
        self._reset_progress(total_formats)

        tmp_scene = None
        tmp_scene_baked = None
        ft_temp = []  # temp scene files / folders to delete at the end
        scene_path = None
        try:
            if camera:
                if cmds.objExists(camera):
                    short = camera.rsplit("|", 1)[-1].rsplit(
                        ":", 1)[-1]
                    if short == "cam_main":
                        # Already named correctly  -- no rename
                        pass
                    else:
                        camera = cmds.rename(camera, "cam_main")
                elif cmds.objExists("cam_main"):
                    camera = "cam_main"
                else:
                    self._log("Camera not found. See Script Editor.")
                    camera = None

            # Save the renamed scene before any baking: MA, USD and FBX
            # prep is destructive, so each of them reopens from this
            # file (or the camera-baked copy below). The artist's own
            # scene comes back from the snapshot restore in the finally.
            scene_path = cmds.file(
                query=True, sceneName=True)
            if scene_path and (do_ma or do_usd or do_fbx):
                tmp_scene, d = self._export_scene_copy(
                    scene_path, "ft")
                ft_temp.append(d or tmp_scene)
            elif do_ma or do_usd or do_fbx:
                self._log(
                    "Scene must be saved before "
                    "MA/USD/FBX export.")
                if do_ma:
                    results["ma"] = False
                if do_usd:
                    results["usd"] = False
                if do_fbx:
                    results["fbx"] = False

            # ---- Bake Alembic camera ----
            cam_bake_ran = False
            if camera and cmds.objExists(camera):
                cam_shapes = cmds.listRelatives(
                    camera, shapes=True, type="camera") or []
                abc_nodes = set(cmds.listConnections(
                    ["{}.{}".format(camera, attr)
                     for attr in ("tx", "ty", "tz",
                                  "rx", "ry", "rz",
                                  "sx", "sy", "sz")],
                    source=True, destination=False,
                    type="AlembicNode") or [])
                for shp in cam_shapes:
                    abc_nodes.update(cmds.listConnections(
                        "{}.focalLength".format(shp),
                        source=True, destination=False,
                        type="AlembicNode") or [])
                if abc_nodes:
                    cam_bake_ran = True
                    sys.stderr.write(
                        "{} Baking Alembic camera...\n".format(LOG_PREFIX))
                    bake_pre = int(start_frame) - 1
                    trs = ["tx", "ty", "tz", "rx", "ry", "rz",
                           "sx", "sy", "sz"]
                    Exporter._unlock_for_bake(
                        ["{}.{}".format(camera, a) for a in trs],
                        log_fn=self._log)
                    cmds.bakeResults(
                        camera,
                        t=(bake_pre, int(end_frame)),
                        at=trs, simulation=True,
                        preserveOutsideKeys=True)
                    for shp in cam_shapes:
                        Exporter._unlock_for_bake(
                            "{}.focalLength".format(shp),
                            log_fn=self._log)
                        cmds.bakeResults(
                            shp,
                            t=(bake_pre, int(end_frame)),
                            at=["focalLength"], simulation=True,
                            preserveOutsideKeys=True)
                    all_plugs = [
                        "{}.{}".format(camera, a) for a in trs]
                    for shp in cam_shapes:
                        all_plugs.append(
                            "{}.focalLength".format(shp))
                    for plug in all_plugs:
                        conns = cmds.listConnections(
                            plug, source=True, destination=False,
                            plugs=True,
                            skipConversionNodes=True) or []
                        for src_plug in conns:
                            src_node = src_plug.split(".")[0]
                            if cmds.nodeType(src_node).startswith(
                                    "animCurve"):
                                continue
                            try:
                                cmds.disconnectAttr(src_plug, plug)
                            except Exception:
                                pass
                    sys.stderr.write(
                        LOG_PREFIX + " Baked Alembic camera: {} "
                        "({} AlembicNode(s) disconnected).\n".format(
                            camera, len(abc_nodes)))

            # Save a second snapshot with camera baked  -- MA/USD/FBX
            # exports reopen from this so they get the baked camera
            # without needing to re-bake each time.
            if tmp_scene and (do_ma or do_usd or do_fbx):
                if cam_bake_ran:
                    tmp_scene_baked, d = self._export_scene_copy(
                        scene_path, "ft_baked")
                    ft_temp.append(d or tmp_scene_baked)
                else:
                    # No camera bake ran, so the scene is unchanged
                    # since the first snapshot -- reuse it instead of
                    # writing an identical (potentially multi-minute)
                    # second save.
                    tmp_scene_baked = tmp_scene

            # ---- ABC ----
            # Runs here, on the live scene, because it is the only
            # format that needs no destructive prep: AbcExport samples
            # the mesh every frame, so an Alembic-driven head is
            # re-cached as it stands and needs no blendshape conversion
            # (prepare_face_track_for_export) and no snapshot reopen.
            # It must still run BEFORE the playblast geo bake below,
            # which is destructive.
            #
            # No static-geo freeze either: export_abc writes with
            # -worldSpace, so a root's transform is baked into the
            # points regardless, and freezing would mutate the scene
            # for nothing.
            if do_abc:
                self._log("Exporting ABC...")
                results["abc"] = exporter.export_abc(
                    paths["abc"], camera, face_meshes, set_geos,
                    start_frame, end_frame)
                self._log_result("ABC", results["abc"])
                self._advance_progress()

            # ---- Bake geo transforms for playblast ----
            # Ensures motion blur on the first frame is clean
            # (no pop from Alembic data starting abruptly).
            if do_mov and face_meshes:
                bake_pre = int(start_frame) - 1
                geo_to_bake = []
                for fm in face_meshes:
                    if not cmds.objExists(fm):
                        continue
                    all_xforms = [fm]
                    all_xforms.extend(
                        cmds.listRelatives(
                            fm, allDescendents=True,
                            type="transform",
                            fullPath=True) or [])
                    for xf in all_xforms:
                        # One query for all 9 TRS plugs with the
                        # type filter applied by Maya, instead of 9
                        # queries + per-connection nodeType calls.
                        try:
                            conns = cmds.listConnections(
                                ["{}.{}".format(xf, attr)
                                 for attr in (
                                     "tx", "ty", "tz",
                                     "rx", "ry", "rz",
                                     "sx", "sy", "sz")],
                                source=True,
                                destination=False,
                                type="AlembicNode") or []
                        except Exception:
                            conns = []
                        if conns:
                            geo_to_bake.append(xf)
                if geo_to_bake:
                    self._log(
                        "Baking {} geo transform(s) for "
                        "playblast...".format(
                            len(geo_to_bake)))
                    # One batched bake -- simulation=True plays the
                    # timeline once per call, not once per node.
                    Exporter._bake_transform_curves(
                        geo_to_bake, bake_pre, int(end_frame),
                        log_fn=self._log)
                    sys.stderr.write(
                        LOG_PREFIX + " Baked {} geo "
                        "transform(s) for playblast.\n"
                        .format(len(geo_to_bake)))

            if do_mov:
                png_mode = False
                mp4_mode = True
                if not Exporter._find_ffmpeg():
                    self._log(
                        "Playblast skipped -- ffmpeg not found.")
                    results["mov"] = False
                else:
                    if mp4_mode:
                        pb_path = paths["mp4_tmp_file"]
                        if not os.path.exists(paths["mp4_tmp_dir"]):
                            os.makedirs(paths["mp4_tmp_dir"])
                    elif png_mode:
                        pb_path = paths["png_file"]
                        if not os.path.exists(paths["png_dir"]):
                            os.makedirs(paths["png_dir"])
                    else:
                        pb_path = paths["mov"]
                    self._log("Exporting Playblast...")
                    raw_pb = self.pb_raw_playblast_cb.isChecked()
                    custom_vt = self.pb_custom_vt_cb.isChecked()
                    chk_scale = self.pb_checker_scale_spin.value()
                    chk_color = self.pb_checker_color_btn._color
                    chk_opacity = self.pb_checker_opacity_spin.value()
                    aa16 = self.pb_aa16_cb.isChecked()
                    mb = self.pb_motion_blur_cb.isChecked()
                    far_clip = self._playblast_far_clip(camera)
                    show_hud = self.pb_hud_overlay_cb.isChecked()
                    wf_overlay = (
                        self.pb_wireframe_overlay_cb.isChecked())
                    wf_opacity = (
                        self.pb_wireframe_opacity_spin.value() / 100.0)
                    wf_color = self.pb_wireframe_color_btn._color
                    results["mov"] = exporter.export_playblast(
                        pb_path, camera, start_frame, end_frame,
                        face_track_mode=True,
                        matchmove_geo=face_meshes,
                        checker_scale=chk_scale,
                        checker_color=chk_color,
                        checker_opacity=chk_opacity,
                        raw_playblast=raw_pb,
                        render_raw_srgb=not custom_vt,
                        msaa_16=aa16, motion_blur=mb,
                        far_clip=far_clip,
                        png_mode=png_mode, mp4_mode=mp4_mode,
                        mp4_output=paths.get("mp4"),
                        show_hud=show_hud,
                        composite_plate_path=paths.get(
                            "composite_plate"),
                        composite_color_path=paths.get(
                            "composite_color"),
                        composite_matte_path=paths.get(
                            "composite_matte"),
                        composite_tmp_dir=paths.get(
                            "composite_tmp"),
                        composite_wireframe_overlay=wf_overlay,
                        composite_wireframe_geo=face_meshes,
                        composite_wireframe_opacity=wf_opacity,
                        composite_wireframe_color=wf_color,
                        shot_name=shot_label)
                    self._log_result("Playblast", results["mov"])

                    # Witness pass -- a second, HUD-less .mp4 from a
                    # locked-off side camera. Runs AFTER the main
                    # playblast so the measuring stick and grid it creates
                    # cannot leak into that render.
                    results["witness"] = (
                        exporter.export_witness_playblast(
                            paths["mp4_witness"],
                            paths["mp4_witness_tmp_file"],
                            camera,
                            start_frame, end_frame,
                            # QC framing distance is driven by the head
                            # geo plus the main camera path only -- set
                            # geo still renders but must not push the
                            # standoff out to enclose the environment.
                            geo_nodes=face_meshes,
                            shot_name=shot_label,
                            auto_place=(
                                self.pb_auto_qc_cam_cb.isChecked())))
                    self._log_result("Witness Playblast",
                                     results["witness"])
                self._advance_progress()

            # MA, USD, and FBX  -- all require destructive scene
            # changes (import refs, strip namespaces, convert
            # ABC to blendshapes).  Reopen from the snapshot
            # saved above, run the prep + export for each format,
            # then restore from the snapshot in the finally block.
            if (do_ma or do_usd or do_fbx) and tmp_scene_baked:
                try:
                    # Reopen from post-camera-bake snapshot  --
                    # playblast geo baking was destructive.
                    self._reopen_scene_copy(tmp_scene_baked, scene_path)

                    if do_ma:
                        self._log("Exporting MA...")
                        static_geos = (
                            [static_geo] if static_geo else [])
                        try:
                            # Import references
                            Exporter._import_all_references(
                                log_fn=self._log)

                            # Strip namespaces
                            all_ns = cmds.namespaceInfo(
                                listOnlyNamespaces=True,
                                recurse=True) or []
                            skip_ns = {"UI", "shared"}
                            all_ns = [ns for ns in all_ns
                                      if ns not in skip_ns]
                            all_ns.sort(key=len, reverse=True)
                            for ns in all_ns:
                                try:
                                    cmds.namespace(
                                        removeNamespace=ns,
                                        mergeNamespaceWithRoot=True)
                                except Exception:
                                    pass

                            def _resolve(name):
                                if not name:
                                    return name
                                long_names = cmds.ls(
                                    name, long=True)
                                if long_names:
                                    return long_names[0]
                                short = name.rsplit(":", 1)[-1]
                                long_names = cmds.ls(
                                    short, long=True)
                                if len(long_names) == 1:
                                    return long_names[0]
                                if len(long_names) > 1:
                                    return long_names[0]
                                return name

                            resolved_meshes = [
                                _resolve(fm)
                                for fm in face_meshes]
                            resolved_statics = [
                                _resolve(sg)
                                for sg in static_geos]
                            resolved_cam = (
                                _resolve(camera)
                                if camera else camera)

                            ma_prep = \
                                exporter.prepare_face_track_for_export(
                                    resolved_meshes,
                                    start_frame, end_frame)
                            export_nodes = ma_prep.get(
                                "select_for_export",
                                resolved_meshes)
                            # Delete history and freeze static geo.
                            # The snapshot restore in the outer finally
                            # reverts it, so no explicit undo needed.
                            if resolved_statics:
                                n_frozen = \
                                    Exporter._prep_static_geo_for_export(
                                        resolved_statics)
                                if n_frozen:
                                    self._log(
                                        "Cleaned {} static geo "
                                        "(history + transforms)."
                                        .format(n_frozen))
                            results["ma"] = exporter.export_ma(
                                paths["ma"], resolved_cam,
                                export_nodes, [],
                                resolved_statics,
                                start_frame=start_frame,
                                end_frame=end_frame)
                        except Exception as exc:
                            self._log(
                                "MA export failed. "
                                "See Script Editor.")
                            sys.stderr.write(
                                LOG_PREFIX + " MA error: "
                                "{}\n".format(exc))
                            results["ma"] = False
                        self._log_result(
                            "MA", results.get("ma", False))
                        self._advance_progress()

                        # Reopen scene before USD/FBX (MA
                        # prep was destructive)
                        # (a failed reopen raises: the formats left
                        # are marked failed below, never exported from
                        # the artist's file on disk)
                        if do_usd or do_fbx:
                            self._reopen_scene_copy(
                                tmp_scene_baked, scene_path)

                    if do_usd:
                        self._log("Exporting USD...")
                        try:
                            usd_prep = \
                                exporter.prepare_face_track_for_export(
                                    face_meshes, start_frame,
                                    end_frame)
                            if not usd_prep[
                                    "select_for_export"]:
                                self._log(
                                    "No geometry found to "
                                    "export.")
                                results["usd"] = False
                            else:
                                static_geos = (
                                    [static_geo]
                                    if static_geo else [])
                                # Delete history and freeze static
                                # geo; scene restore happens in the
                                # outer finally.
                                if static_geos:
                                    n_frozen = \
                                        Exporter._prep_static_geo_for_export(
                                            static_geos)
                                    if n_frozen:
                                        self._log(
                                            "Cleaned {} static "
                                            "geo (history + "
                                            "transforms)."
                                            .format(n_frozen))
                                results["usd"] = \
                                    exporter.export_usd(
                                        paths["usd"], camera,
                                        usd_prep[
                                            "select_for_export"
                                        ],
                                        static_geos,
                                        start_frame, end_frame)
                        except Exception as exc:
                            self._log(
                                "USD export failed. "
                                "See Script Editor.")
                            sys.stderr.write(
                                LOG_PREFIX + " USD error: "
                                "{}\n".format(exc))
                            results["usd"] = False
                        self._log_result(
                            "USD",
                            results.get("usd", False))
                        self._advance_progress()

                        # Reopen scene before FBX (USD prep
                        # was destructive)
                        if do_fbx:
                            self._reopen_scene_copy(
                                tmp_scene_baked, scene_path)

                    if do_fbx:
                        self._log("Exporting FBX...")
                        try:
                            prep = \
                                exporter.prepare_face_track_for_export(
                                    face_meshes, start_frame,
                                    end_frame)
                            if not prep["select_for_export"]:
                                self._log(
                                    "No geometry found to "
                                    "export.")
                                results["fbx"] = False
                            else:
                                static_geos = (
                                    [static_geo]
                                    if static_geo else [])
                                # Delete history and freeze static
                                # geo; scene restore happens in the
                                # outer finally.
                                if static_geos:
                                    n_frozen = \
                                        Exporter._prep_static_geo_for_export(
                                            static_geos)
                                    if n_frozen:
                                        self._log(
                                            "Cleaned {} static "
                                            "geo (history + "
                                            "transforms)."
                                            .format(n_frozen))
                                results["fbx"] = \
                                    exporter.export_fbx(
                                        paths["fbx"], camera,
                                        prep[
                                            "select_for_export"
                                        ],
                                        [], static_geos,
                                        start_frame, end_frame,
                                        export_input_connections=True)
                        except Exception as exc:
                            self._log(
                                "FBX export failed. "
                                "See Script Editor.")
                            sys.stderr.write(
                                LOG_PREFIX + " FBX error: "
                                "{}\n".format(exc))
                            results["fbx"] = False
                        self._log_result(
                            "FBX",
                            results.get("fbx", False))
                        self._advance_progress()

                except Exception as exc:
                    self._log("Export error. See Script Editor.")
                    sys.stderr.write(
                        LOG_PREFIX + " Export error: "
                        "{}\n".format(exc))
                    # Anything that did not get to run failed; without
                    # this the run reported success with files missing.
                    for key, wanted in (("ma", do_ma), ("usd", do_usd),
                                        ("fbx", do_fbx)):
                        if wanted and key not in results:
                            results[key] = False

        finally:
            self._restore_scene_snapshot()
            for tmp in ft_temp:
                if os.path.isdir(tmp):
                    shutil.rmtree(tmp, ignore_errors=True)
                else:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass

        self._finish_export(results, paths, original_sel)

    def _finish_export(self, results, paths, original_sel):
        self._hide_progress()

        if original_sel:
            cmds.select(original_sel, replace=True)
        else:
            cmds.select(clear=True)

        failed = [k for k, v in results.items() if not v]
        if failed:
            self._log("Export finished with errors. See Script Editor.")
            self._confirm_dialog(
                "Export Complete (with errors)",
                "Export Genie {}\n\nSome exports failed: {}\n"
                "See Script Editor for details.".format(
                    TOOL_VERSION,
                    ", ".join(f.upper() for f in failed)))
        else:
            self._log("Export complete.")
            self._confirm_dialog(
                "Export Complete",
                "All exports completed successfully!")


# ---------------------------------------------------------------------------
# Entry Points
# ---------------------------------------------------------------------------
def launch():
    """Open the Export Genie UI. Called by the shelf button.

    Aggressively clears all cached versions of the module so the
    latest .py on disk is always used  -- no restart required.
    """
    import importlib

    # 1. Remove any cached module object
    sys.modules.pop("ExportGenie", None)

    # 2. Invalidate bytecode caches so Python re-reads the .py
    importlib.invalidate_caches()

    # 3. Delete stale .pyc files next to the script
    scripts_dir = os.path.join(
        cmds.internalVar(userAppDir=True), "scripts")
    pyc_cache = os.path.join(scripts_dir, "__pycache__")
    if os.path.isdir(pyc_cache):
        for f in os.listdir(pyc_cache):
            if f.startswith("ExportGenie.") and f.endswith(
                    (".pyc", ".pyo")):
                try:
                    os.remove(os.path.join(pyc_cache, f))
                except Exception:
                    pass

    # 4. Fresh import from disk  -- use spec loader to bypass any
    #    residual import cache that __import__ might still honour.
    scripts_file = os.path.join(scripts_dir, "ExportGenie.py")
    if os.path.isfile(scripts_file):
        spec = importlib.util.spec_from_file_location(
            "ExportGenie", scripts_file)
        _self_mod = importlib.util.module_from_spec(spec)
        sys.modules["ExportGenie"] = _self_mod
        spec.loader.exec_module(_self_mod)
    else:
        import ExportGenie as _self_mod
    _self_mod._launch_inner()


def _launch_inner():
    """Internal launcher  -- called after the module has been reloaded."""
    global _ui_instance

    # Tear down existing workspace control if present
    if cmds.workspaceControl(WORKSPACE_CONTROL_NAME, exists=True):
        cmds.deleteUI(WORKSPACE_CONTROL_NAME)

    _ui_instance = ExportGenieWidget()
    _ui_instance.show(
        dockable=True, area="right", floating=False,
        width=440, height=480, retain=False,
        uiScript="import ExportGenie; ExportGenie._restore_ui()",
    )

    # Tab alongside Attribute Editor (falls back to floating if AE closed)
    try:
        cmds.workspaceControl(
            WORKSPACE_CONTROL_NAME, edit=True,
            tabToControl=("AttributeEditor", -1),
            label="Export Genie  {}".format(TOOL_VERSION))
    except Exception:
        pass

    _ui_instance._register_scene_jobs()


def _restore_ui():
    """Called by workspaceControl uiScript to (re)build UI contents."""
    import importlib
    sys.modules.pop("ExportGenie", None)
    importlib.invalidate_caches()
    # Delete stale .pyc files
    _scripts = os.path.join(
        cmds.internalVar(userAppDir=True), "scripts")
    _cache = os.path.join(_scripts, "__pycache__")
    if os.path.isdir(_cache):
        for _f in os.listdir(_cache):
            if _f.startswith("ExportGenie.") and _f.endswith(
                    (".pyc", ".pyo")):
                try:
                    os.remove(os.path.join(_cache, _f))
                except Exception:
                    pass
    _scripts_file = os.path.join(_scripts, "ExportGenie.py")
    if os.path.isfile(_scripts_file):
        spec = importlib.util.spec_from_file_location(
            "ExportGenie", _scripts_file)
        _self_mod = importlib.util.module_from_spec(spec)
        sys.modules["ExportGenie"] = _self_mod
        spec.loader.exec_module(_self_mod)
    else:
        # sys.modules entry was popped above, so this import already
        # executes the module fresh; a reload() here ran it twice.
        import ExportGenie as _self_mod
    _self_mod._restore_ui_inner()


def _restore_ui_inner():
    """Build the UI from THIS module's globals (called on the freshly
    loaded module by _restore_ui, so no class or global is stale)."""
    global _ui_instance
    cmds.workspaceControl(
        WORKSPACE_CONTROL_NAME, edit=True,
        label="Export Genie  {}".format(TOOL_VERSION))
    _ui_instance = ExportGenieWidget()

    # Reparent into existing workspace control
    ptr = MQtUtil.findControl(WORKSPACE_CONTROL_NAME)
    if ptr:
        ctrl_widget = wrapInstance(int(ptr), QWidget)
        if ctrl_widget.layout():
            ctrl_widget.layout().addWidget(_ui_instance)

    _ui_instance._register_scene_jobs()




# ---------------------------------------------------------------------------
# Installer
# ---------------------------------------------------------------------------
def _get_maya_app_dir():
    """Return the user's Maya application directory."""
    return os.path.normpath(cmds.internalVar(userAppDir=True))


def _get_scripts_dir():
    """Return the user's Maya scripts directory."""
    return os.path.join(_get_maya_app_dir(), "scripts")


def _get_icons_dir():
    """Return the user's Maya icons directory (create if needed)."""
    icons_dir = os.path.join(_get_maya_app_dir(), "prefs", "icons")
    if not os.path.exists(icons_dir):
        os.makedirs(icons_dir)
    return icons_dir


def _install_icon():
    """Decode the embedded icon and write it to Maya's icons directory."""
    icon_path = os.path.join(_get_icons_dir(), ICON_FILENAME)
    icon_bytes = base64.b64decode(ICON_DATA)
    with open(icon_path, "wb") as f:
        f.write(icon_bytes)
    return icon_path


def _create_shelf_button():
    """Create the shelf button on the currently active shelf."""
    # Install the icon file
    _install_icon()

    # Get the active shelf
    top_shelf = mel.eval("$temp = $gShelfTopLevel")
    current_shelf = cmds.shelfTabLayout(
        top_shelf, query=True, selectTab=True
    )

    # Remove existing buttons to avoid duplicates (current + legacy
    # names) from EVERY shelf, not just the active one, so installing
    # with a different shelf selected does not leave a second button.
    _legacy_labels = {SHELF_BUTTON_LABEL, "Export_Genie"}
    existing = []
    for shelf in cmds.shelfTabLayout(
            top_shelf, query=True, childArray=True) or []:
        try:
            shelf_path = cmds.shelfLayout(
                shelf, query=True, fullPathName=True)
            existing.extend(
                shelf_path + "|" + child
                for child in cmds.shelfLayout(
                    shelf_path, query=True, childArray=True) or [])
        except Exception:
            pass
    for btn in existing:
        try:
            if cmds.shelfButton(btn, query=True, exists=True):
                label = cmds.shelfButton(btn, query=True, label=True)
                if label in _legacy_labels:
                    cmds.deleteUI(btn)
        except Exception:
            pass

    # Create the button
    cmds.shelfButton(
        parent=current_shelf,
        label=SHELF_BUTTON_LABEL,
        annotation="Export Genie: Export to .ma, .fbx, .abc, .jsx",
        image1=ICON_FILENAME,
        command=(
            "import sys, importlib, os, maya.cmds\n"
            "sys.modules.pop('ExportGenie', None)\n"
            "importlib.invalidate_caches()\n"
            "_sd = os.path.join("
            "maya.cmds.internalVar(userAppDir=True),"
            "'scripts','__pycache__')\n"
            "[os.remove(os.path.join(_sd,f)) "
            "for f in os.listdir(_sd) "
            "if f.startswith('ExportGenie.') "
            "and f.endswith(('.pyc','.pyo'))] "
            "if os.path.isdir(_sd) else None\n"
            "import ExportGenie\n"
            "ExportGenie.launch()\n"
        ),
        sourceType="python",
    )


def install():
    """Install the tool: copy to scripts dir and create shelf button."""
    # Show a splash dialog immediately so the user knows something is happening
    try:
        from PySide6.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout
        from PySide6.QtCore import Qt
    except ImportError:
        from PySide2.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout
        from PySide2.QtCore import Qt

    splash = QDialog(None, Qt.FramelessWindowHint)
    splash.setStyleSheet(
        "QDialog { background: #2b2b2b; border: 2px solid #555; "
        "border-radius: 10px; }"
        "QLabel { color: #e0e0e0; }")
    layout = QVBoxLayout(splash)
    layout.setContentsMargins(40, 30, 40, 30)
    lbl = QLabel("Export Genie {} is being installed.\n"
                 "Please stand by\u2026".format(TOOL_VERSION))
    lbl.setAlignment(Qt.AlignCenter)
    lbl.setStyleSheet(
        "font-size: {}; font-weight: bold;".format(_scaled_px(18)))
    layout.addWidget(lbl)
    splash.adjustSize()
    splash.show()
    QApplication.processEvents()
    try:
        _install_with_splash(splash)
    finally:
        # Also closed in the body before the result dialog; this covers
        # an exception partway through the install.
        splash.close()


def _install_with_splash(splash):
    """Body of install(), run while the splash dialog is showing."""
    # Resolve source file  -- if __file__ points into __pycache__
    # (stale bytecache), walk up to the actual .py location.
    source_file = os.path.abspath(__file__)
    if os.path.basename(os.path.dirname(source_file)) == "__pycache__":
        source_file = os.path.join(
            os.path.dirname(os.path.dirname(source_file)),
            TOOL_NAME + ".py")
    scripts_dir = _get_scripts_dir()
    dest_file = os.path.join(scripts_dir, "ExportGenie.py")
    installed_items = []
    removed_items = []

    # --- Remove legacy versions (pre-rename) ---
    _legacy_scripts = ["maya_multi_export.py"]
    _legacy_icons = ["maya_multi_export.png"]
    _legacy_modules = ["maya_multi_export"]
    for old_script in _legacy_scripts:
        old_path = os.path.join(scripts_dir, old_script)
        if os.path.isfile(old_path):
            try:
                os.remove(old_path)
                removed_items.append(("Removed old script", old_path))
            except OSError:
                pass
    icons_dir = _get_icons_dir()
    for old_icon in _legacy_icons:
        old_path = os.path.join(icons_dir, old_icon)
        if os.path.isfile(old_path):
            try:
                os.remove(old_path)
                removed_items.append(("Removed old icon", old_path))
            except OSError:
                pass
    # Clear legacy .pyc caches
    pycache_dir = os.path.join(scripts_dir, "__pycache__")
    if os.path.isdir(pycache_dir):
        for old_mod in _legacy_modules:
            for f in os.listdir(pycache_dir):
                if f.startswith(old_mod) and f.endswith(".pyc"):
                    try:
                        os.remove(os.path.join(pycache_dir, f))
                    except OSError:
                        pass
    # Evict legacy modules from the interpreter
    for old_mod in _legacy_modules:
        sys.modules.pop(old_mod, None)

    # Copy self to Maya's scripts directory (if not already there).
    # Use shutil.copy (not copy2) so the destination file's timestamp
    # reflects the actual install time rather than the source file's
    # creation/download date.
    same_file = False
    try:
        same_file = os.path.samefile(source_file, dest_file)
    except (OSError, ValueError):
        same_file = (os.path.normpath(source_file)
                     == os.path.normpath(dest_file))
    if not same_file:
        if not os.path.exists(scripts_dir):
            os.makedirs(scripts_dir)
        shutil.copy(source_file, dest_file)
        installed_items.append(("Script (copied)", dest_file))
    else:
        installed_items.append(("Script (in place)", dest_file))

    # Copy bundled bin/ directory (contains ffmpeg for Windows/macOS)
    source_dir = os.path.dirname(source_file)

    source_bin = os.path.join(source_dir, "bin")
    dest_bin = os.path.join(scripts_dir, "bin")
    if sys.platform == "win32":
        dest_ffmpeg = os.path.join(dest_bin, "win", "ffmpeg.exe")
    elif sys.platform == "darwin":
        dest_ffmpeg = os.path.join(dest_bin, "mac", "ffmpeg")
    else:
        dest_ffmpeg = None

    same_bin = False
    try:
        same_bin = (os.path.isdir(dest_bin)
                    and os.path.samefile(source_bin, dest_bin))
    except (OSError, ValueError):
        same_bin = (os.path.normpath(source_bin)
                    == os.path.normpath(dest_bin))

    ffmpeg_existed = (dest_ffmpeg
                      and os.path.isfile(dest_ffmpeg))
    ffmpeg_copied = False

    if os.path.isdir(source_bin) and not same_bin:
        # Only copy the platform-relevant subdirectory so a macOS
        # install doesn't end up with a Windows ffmpeg (and vice
        # versa).
        if sys.platform == "win32":
            platform_subdir = "win"
        elif sys.platform == "darwin":
            platform_subdir = "mac"
        else:
            platform_subdir = None
        source_platform_bin = (
            os.path.join(source_bin, platform_subdir)
            if platform_subdir else None)

        if source_platform_bin and os.path.isdir(source_platform_bin):
            dest_platform_bin = os.path.join(
                dest_bin, platform_subdir)
            # On macOS, explicitly remove the previous ffmpeg binary
            # before copying so stale permissions / quarantine state
            # don't survive the overwrite.
            if sys.platform == "darwin" and ffmpeg_existed:
                try:
                    os.remove(dest_ffmpeg)
                except OSError:
                    pass
            if not os.path.exists(dest_platform_bin):
                os.makedirs(dest_platform_bin)
            shutil.copytree(
                source_platform_bin, dest_platform_bin,
                dirs_exist_ok=True)
            ffmpeg_copied = (dest_ffmpeg
                             and os.path.isfile(dest_ffmpeg))
            # Report non-ffmpeg bundled files (ffmpeg gets its
            # own detailed entry below).
            for root, _dirs, files in os.walk(dest_platform_bin):
                for fname in files:
                    fpath = os.path.join(root, fname)
                    if dest_ffmpeg and os.path.normpath(fpath) \
                            == os.path.normpath(dest_ffmpeg):
                        continue
                    installed_items.append(("Bundled", fpath))

    # Ensure macOS ffmpeg binary is executable and clear
    # Gatekeeper quarantine attribute (runs on every install,
    # including when source_bin == dest_bin).
    if sys.platform == "darwin" and dest_ffmpeg and os.path.isfile(
            dest_ffmpeg):
        try:
            os.chmod(dest_ffmpeg, 0o755)
        except OSError:
            pass
        xattr_ok = False
        try:
            subprocess.run(
                ["xattr", "-d",
                 "com.apple.quarantine", dest_ffmpeg],
                check=False,
                capture_output=True)
            xattr_ok = True
        except Exception:
            pass
        if ffmpeg_copied and ffmpeg_existed:
            action = "Replaced"
        elif ffmpeg_copied:
            action = "Installed"
        else:
            action = "Replaced"
        detail = "{}; chmod 755".format(action)
        if xattr_ok:
            detail += "; quarantine xattr removed"
        installed_items.append(("ffmpeg", detail))
    elif dest_ffmpeg and not os.path.isfile(dest_ffmpeg):
        installed_items.append((
            "ffmpeg NOT FOUND",
            "expected at {}".format(dest_ffmpeg)))

    # Copy bundled templates/ directory (Nuke .nk template, etc.).
    # The .nk exporter resolves its template via _nk_template_path,
    # which expects <scripts_dir>/templates/ to exist.
    source_templates = os.path.join(source_dir, "templates")
    dest_templates = os.path.join(scripts_dir, "templates")
    same_templates = False
    try:
        same_templates = (
            os.path.isdir(dest_templates)
            and os.path.samefile(source_templates, dest_templates))
    except (OSError, ValueError):
        same_templates = (os.path.normpath(source_templates)
                          == os.path.normpath(dest_templates))
    if os.path.isdir(source_templates) and not same_templates:
        try:
            shutil.copytree(
                source_templates, dest_templates,
                dirs_exist_ok=True)
            for fname in sorted(os.listdir(dest_templates)):
                fpath = os.path.join(dest_templates, fname)
                if os.path.isfile(fpath):
                    installed_items.append(("Template", fpath))
        except Exception as exc:
            installed_items.append((
                "Templates COPY FAILED",
                "{} -> {}: {}".format(
                    source_templates, dest_templates, exc)))
    elif not os.path.isdir(source_templates):
        installed_items.append((
            "Templates NOT FOUND in installer",
            "expected at {}".format(source_templates)))
    else:
        # Same path -- already in scripts dir.
        for fname in sorted(os.listdir(dest_templates)):
            fpath = os.path.join(dest_templates, fname)
            if os.path.isfile(fpath):
                installed_items.append(("Template (in place)", fpath))

    # Clear compiled .pyc cache to ensure a fresh import.
    # Remove ALL ExportGenie .pyc/.pyo files  -- match broadly to
    # catch any cpython version variants.
    pycache_dir = os.path.join(scripts_dir, "__pycache__")
    if os.path.isdir(pycache_dir):
        for f in os.listdir(pycache_dir):
            if f.startswith(TOOL_NAME) and f.endswith(
                    (".pyc", ".pyo")):
                try:
                    os.remove(os.path.join(pycache_dir, f))
                except OSError:
                    pass

    # Force-load the freshly copied .py from disk, bypassing any
    # cached module or stale bytecode that Python's import may return.
    sys.modules.pop(TOOL_NAME, None)
    import importlib
    importlib.invalidate_caches()
    spec = importlib.util.spec_from_file_location(
        TOOL_NAME, dest_file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[TOOL_NAME] = mod
    spec.loader.exec_module(mod)

    # Create shelf button and show dialog using the freshly loaded module
    mod._create_shelf_button()
    icon_path = os.path.join(_get_icons_dir(), ICON_FILENAME)
    if os.path.isfile(icon_path):
        installed_items.append(("Shelf icon", icon_path))

    # Build the installed-items summary
    summary_lines = []
    for label, path in installed_items:
        summary_lines.append("  {}:  {}".format(label, path))
    summary = "\n".join(summary_lines)

    # Build the removed-items summary (if any legacy files were cleaned up)
    removed_section = ""
    if removed_items:
        removed_lines = []
        for label, path in removed_items:
            removed_lines.append("  {}:  {}".format(label, path))
        removed_section = (
            "\nCleaned up old version:\n"
            "{}\n".format("\n".join(removed_lines)))

    splash.close()

    # If the UI was already open, tear it down and relaunch from the
    # freshly loaded module so the version shown on the tab and in the
    # header updates immediately  -- no restart required.
    ui_was_open = cmds.workspaceControl(
        WORKSPACE_CONTROL_NAME, exists=True)

    cmds.confirmDialog(
        title="Install Complete",
        message=(
            "SUCCESS!\n\n"
            "Export Genie {} installed.\n\n"
            "Installed files:\n"
            "{}\n"
            "{}\n"
            "A shelf button has been added to your current shelf.\n"
            "Click it to open the export tool."
        ).format(mod.TOOL_VERSION, summary, removed_section),
        button=["OK"],
    )

    if ui_was_open:
        mod.launch()


def onMayaDroppedPythonFile(*args, **kwargs):
    """Maya drag-and-drop hook  -- called when this file is dropped
    into the viewport.

    Maya 2022+ uses ``importlib.import_module()`` to load the dropped
    file.  Unlike the older ``imp.load_module()`` (Maya ≤2020), this
    returns the **cached** module from ``sys.modules`` when one exists.
    If an older version of ExportGenie is already installed in the
    scripts directory, Maya loads THAT instead of the dragged file,
    making ``__file__`` point to the installed copy and causing
    ``install()`` to skip the copy (source == dest).

    Fix: Maya adds the drop directory to ``sys.path[0]`` before the
    import.  By popping the cached module and re-importing, Python
    finds the NEW file in the drop directory first.
    """
    import importlib

    # Evict the cached (possibly stale) module and clear bytecode
    # caches so the re-import picks up the dragged file.
    sys.modules.pop("ExportGenie", None)
    importlib.invalidate_caches()
    scripts_dir = os.path.join(
        cmds.internalVar(userAppDir=True), "scripts")
    pycache = os.path.join(scripts_dir, "__pycache__")
    if os.path.isdir(pycache):
        for f in os.listdir(pycache):
            if f.startswith("ExportGenie.") and f.endswith(
                    (".pyc", ".pyo")):
                try:
                    os.remove(os.path.join(pycache, f))
                except Exception:
                    pass

    # Re-import  -- sys.path[0] is the drop directory (set by Maya),
    # so this loads the NEW dragged file, not the installed copy.
    try:
        mod = importlib.import_module("ExportGenie")
    except Exception:
        # Fall back to our own install() if re-import fails.
        install()
        return

    mod.install()
