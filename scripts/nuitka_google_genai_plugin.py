"""Keep generated modules that overflow MSVC's C compiler heap as bundled bytecode.

The modules remain included in the onefile executable and are interpreted by
Nuitka's embedded Python runtime; they are not excluded from the application.
"""
from nuitka.plugins.PluginBase import NuitkaPluginBase


class NuitkaPluginLargeGeneratedModules(NuitkaPluginBase):
    plugin_name = __name__

    _BYTECODE_MODULES = {
        "google.genai.types",
        "yt_dlp.extractor.lazy_extractors",
    }

    def decideCompilation(self, module_name):
        if str(module_name) in self._BYTECODE_MODULES:
            return "bytecode"
        return None
