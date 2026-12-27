"""A second picture to choose when a converted game starts: the 3D drawn at 75% of the size, then enlarged and
sharpened, for more frames per second (pehost/src/picture.c asks, and does it).

Unity's Universal Render Pipeline draws smaller by itself, with AMD's FSR 1.0 to enlarge and sharpen. A Windows build
has the shaders for it only if its makers left them in, and Unity uses the nearest variant when the right one is
missing, which shows wrong colours. So the choice is there only when all of them are, translated.
"""
from .shader_model import Shader
from .typetree import SerializedFile

SCALE = 0.75  # of the width and height
INFO_KEY = "GamePorterSmallerPicture"  # Info.plist; the app asks when it is there
_URP = "Hidden/Universal Render Pipeline/"
NEEDS = {  # shader: the keyword of the variant FSR draws with
    _URP + "UberPost": "_GAMMA_20",       # the picture in the colours FSR wants, from one of these two
    _URP + "Scaling Setup": "_GAMMA_20",
    _URP + "Edge Adaptive Spatial Upsampling": None,
    _URP + "FinalPost": "_RCAS",          # sharpens, and gives the colours back
}


def missing(files, tree):
    """What FSR needs and a game doesn't have, sorted (empty: the choice can be offered). files: {shader name: the
    converted serialized files that have it} for the shaders in NEEDS; tree: the layout of a Shader."""
    return sorted(name + (f" ({keyword})" if keyword else "") for name, keyword in NEEDS.items()
                  if not files.get(name) or not all(_draws(path, tree, name, keyword) for path in files[name]))


def _draws(path, tree, name, keyword):
    """True when the shader `name` in this file has a translated variant with (or without) the keyword."""
    sf, wanted = SerializedFile(str(path)), name.encode()
    try:
        shaders = (Shader(sf.read_object(pid, tree)) for pid, o in sf.objects.items()
                   if o["class_id"] == 48 and wanted in sf.object_bytes(pid))
        return any(shader.name == name and any(p["stage"] == "progFragment" and (not keyword or keyword in p["keywords"])
                                               for p in shader.programs()) for shader in shaders)
    finally:
        sf.data.close()
