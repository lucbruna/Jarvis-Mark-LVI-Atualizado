"""Keep Google's very large generated GenAI type module as bundled bytecode.

Nuitka's C backend can exhaust MSVC's compiler heap on this generated module.
The module remains bundled in the onefile executable and is interpreted by
Nuitka's embedded Python runtime; it is not excluded from the application.
"""
from nuitka.plugins.PluginBase import NuitkaPluginBase


class NuitkaPluginGoogleGenaiTypes(NuitkaPluginBase):
    plugin_name = __name__

    def decideCompilation(self, module_name):
        if str(module_name) == "google.genai.types":
            return "bytecode"
        return None
