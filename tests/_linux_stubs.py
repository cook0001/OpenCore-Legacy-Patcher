import importlib
import sys
import types


class AutoWxModule(types.ModuleType):
    """Minimal permissive wxPython module stub for headless non-macOS test runs."""

    def __init__(self, name: str):
        super().__init__(name)
        self.__path__ = []
        self.Frame = type("Frame", (), {})
        self.Dialog = type("Dialog", (), {})
        self.Panel = type("Panel", (), {})
        self.CheckBox = type("CheckBox", (), {})
        self.MessageDialog = type("MessageDialog", (), {})
        self.Event = object
        self.YES = 2
        self.NO = 8
        self.OK = 4
        self.ID_YES = 5103
        self.ID_NO = 5104
        self.ID_OK = 5100
        self.ID_CANCEL = 5101
        self.ID_PREFERENCES = 5022
        self.ID_EXIT = 5006
        self.ID_ABOUT = 5014
        self.YES_NO = 10
        self.NO_DEFAULT = 128
        self.YES_DEFAULT = 0
        self.CANCEL = 16
        self.ICON_WARNING = 4
        self.ICON_QUESTION = 8
        self.ICON_INFORMATION = 16
        self.ICON_ERROR = 32
        self.FONTWEIGHT_BOLD = 1
        self.FONTWEIGHT_NORMAL = 0
        self.FONTSTYLE_NORMAL = 0
        self.FONTFAMILY_DEFAULT = 70
        self.FONTFAMILY_TELETYPE = 75
        self.FONTENCODING_DEFAULT = 0
        self.HORIZONTAL = 1
        self.VERTICAL = 2
        self.ALL = 1
        self.LEFT = 16
        self.RIGHT = 32
        self.TOP = 64
        self.BOTTOM = 128
        self.EXPAND = 2
        self.ALIGN_CENTER = 4
        self.ALIGN_CENTER_HORIZONTAL = 256
        self.ALIGN_CENTER_VERTICAL = 512
        self.ALIGN_LEFT = 1024
        self.ALIGN_RIGHT = 2048
        self.GA_HORIZONTAL = 4
        self.GA_SMOOTH = 32
        self.ST_NO_AUTORESIZE = 1
        self.TE_MULTILINE = 32
        self.TE_READONLY = 16
        self.TE_RICH2 = 32768
        self.DEFAULT_FRAME_STYLE = 0
        self.RESIZE_BORDER = 0
        self.MAXIMIZE_BOX = 0
        self.MessageBox = lambda *a, **kw: self.NO
        self.CallAfter = lambda fn, *a, **kw: fn(*a, **kw)
        self.Yield = lambda *a, **kw: None

    def __getattr__(self, item: str):
        return type(item, (), {})


def install_wx_stubs_if_needed() -> dict[str, types.ModuleType]:
    """Install wx, markdown2, and applescript stubs only if absent."""
    added: dict[str, types.ModuleType] = {}

    def _ensure(name: str, factory) -> types.ModuleType:
        if name in sys.modules:
            return sys.modules[name]
        try:
            return importlib.import_module(name)
        except ImportError:
            mod = factory(name)
            sys.modules[name] = mod
            added[name] = mod
            return mod

    try:
        importlib.import_module("wx")
    except ImportError:
        wx_mod = _ensure("wx", AutoWxModule)
        wx_adv = _ensure("wx.adv", AutoWxModule)
        wx_html2 = _ensure("wx.html2", AutoWxModule)
        wx_lib = _ensure("wx.lib", AutoWxModule)
        wx_lib_agw = _ensure("wx.lib.agw", AutoWxModule)
        wx_lib_agw_hyperlink = _ensure("wx.lib.agw.hyperlink", AutoWxModule)
        wx_mod.adv = wx_adv
        wx_mod.html2 = wx_html2
        wx_mod.lib = wx_lib
        wx_lib.agw = wx_lib_agw
        wx_lib_agw.hyperlink = wx_lib_agw_hyperlink

    def _make_markdown2(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.markdown = lambda text, *a, **kw: text
        return mod

    _ensure("markdown2", _make_markdown2)
    _ensure("applescript", types.ModuleType)

    def _make_cocoa(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.NSApp = None
        mod.NSApplication = type("NSApplication", (), {})
        return mod

    _ensure("Cocoa", _make_cocoa)
    return added


def install_linux_stubs_if_needed(include_packaging_stubs: bool = False) -> dict[str, types.ModuleType]:
    """Install minimal stubs for macOS-only or absent optional dependencies."""
    added: dict[str, types.ModuleType] = {}

    def _ensure_stub(name: str, setup=None) -> types.ModuleType:
        if name in sys.modules:
            return sys.modules[name]
        try:
            return importlib.import_module(name)
        except ImportError:
            mod = types.ModuleType(name)
            if setup:
                setup(mod)
            sys.modules[name] = mod
            added[name] = mod
            return mod

    def _setup_objc(mod: types.ModuleType) -> None:
        def _load_bundle_functions(_bundle, module_globals, function_info, *_args, **_kwargs):
            if isinstance(module_globals, dict):
                for entry in function_info or ():
                    name = entry[0] if isinstance(entry, (tuple, list)) and entry else entry
                    if isinstance(name, str):
                        module_globals[name] = lambda *a, **kw: 0

        def _load_bundle_variables(_bundle, module_globals, variable_info, *_args, **_kwargs):
            if isinstance(module_globals, dict):
                for entry in variable_info or ():
                    name = entry[0] if isinstance(entry, (tuple, list)) and entry else entry
                    if isinstance(name, str):
                        module_globals[name] = 0

        mod.loadBundleFunctions = _load_bundle_functions
        mod.loadBundleVariables = _load_bundle_variables

    def _setup_cf(mod: types.ModuleType) -> None:
        mod.kCFAllocatorDefault = None
        mod.kCFPreferencesAnyHost = None
        mod.kCFPreferencesAnyUser = None
        mod.CFPreferencesCopyValue = lambda *args, **kwargs: None
        mod.CFRelease = lambda *args, **kwargs: None

    def _setup_foundation(mod: types.ModuleType) -> None:
        mod.NSBundle = type(
            "NSBundle",
            (),
            {
                "bundleWithPath_": classmethod(lambda cls, path: None),
                "bundleWithIdentifier_": classmethod(lambda cls, ident: None),
            },
        )
        mod.NSUserDefaults = type(
            "NSUserDefaults",
            (),
            {"standardUserDefaults": classmethod(lambda cls: types.SimpleNamespace(dictionaryRepresentation=lambda: {}))},
        )

    def _setup_pyobjc_tools(mod: types.ModuleType) -> None:
        mod.__path__ = []
        conversion = types.ModuleType("PyObjCTools.Conversion")
        conversion.propertyListFromPythonCollection = lambda x: x
        conversion.pythonCollectionFromPropertyList = lambda x: x
        mod.Conversion = conversion
        sys.modules["PyObjCTools.Conversion"] = conversion
        added["PyObjCTools.Conversion"] = conversion

    def _setup_sip(mod: types.ModuleType) -> None:
        class _SipXnu:
            def __init__(self, *args, **kwargs):
                pass

            def get_sip_status(self):
                return types.SimpleNamespace(value=0, can_edit_root=True, can_load_arbitrary_kexts=True)

        mod.SipXnu = _SipXnu

    def _setup_requests(mod: types.ModuleType) -> None:
        mod.__path__ = []

        class RequestException(Exception):
            pass

        exceptions = types.ModuleType("requests.exceptions")
        exceptions.RequestException = RequestException
        exceptions.Timeout = RequestException
        exceptions.TooManyRedirects = RequestException
        exceptions.ConnectionError = RequestException
        exceptions.HTTPError = RequestException

        adapters = types.ModuleType("requests.adapters")

        class HTTPAdapter:
            def __init__(self, *args, **kwargs):
                pass

        adapters.HTTPAdapter = HTTPAdapter

        response_cls = type(
            "Response",
            (),
            {"status_code": 200, "content": b"", "text": "", "headers": {}, "json": lambda self: {}},
        )
        session_cls = type(
            "Session",
            (),
            {
                "get": lambda self, *a, **kw: response_cls(),
                "head": lambda self, *a, **kw: response_cls(),
                "mount": lambda self, *a, **kw: None,
                "close": lambda self: None,
            },
        )

        mod.exceptions = exceptions
        mod.adapters = adapters
        mod.RequestException = RequestException
        mod.Response = response_cls
        mod.Session = session_cls
        mod.get = lambda *args, **kwargs: response_cls()
        mod.head = lambda *args, **kwargs: response_cls()
        sys.modules["requests.exceptions"] = exceptions
        sys.modules["requests.adapters"] = adapters
        added["requests.exceptions"] = exceptions
        added["requests.adapters"] = adapters

    def _setup_urllib3(mod: types.ModuleType) -> None:
        mod.__path__ = []
        util_mod = types.ModuleType("urllib3.util")
        util_mod.__path__ = []
        retry_mod = types.ModuleType("urllib3.util.retry")

        class Retry:
            def __init__(self, *args, **kwargs):
                pass

        retry_mod.Retry = Retry
        util_mod.retry = retry_mod
        mod.util = util_mod
        sys.modules["urllib3.util"] = util_mod
        sys.modules["urllib3.util.retry"] = retry_mod
        added["urllib3.util"] = util_mod
        added["urllib3.util.retry"] = retry_mod

    _ensure_stub("objc", _setup_objc)
    _ensure_stub("CoreFoundation", _setup_cf)
    _ensure_stub("Foundation", _setup_foundation)
    _ensure_stub("PyObjCTools", _setup_pyobjc_tools)
    _ensure_stub("py_sip_xnu", _setup_sip)
    _ensure_stub("requests", _setup_requests)
    _ensure_stub("urllib3", _setup_urllib3)

    if include_packaging_stubs:
        def _setup_macos_pkg_builder(mod: types.ModuleType) -> None:
            mod.__path__ = []
            mpb_utils = types.ModuleType("macos_pkg_builder.utilities")
            mpb_utils.__path__ = []
            mpb_signing = types.ModuleType("macos_pkg_builder.utilities.signing")
            mpb_utils.signing = mpb_signing
            mod.utilities = mpb_utils
            sys.modules["macos_pkg_builder.utilities"] = mpb_utils
            sys.modules["macos_pkg_builder.utilities.signing"] = mpb_signing
            added["macos_pkg_builder.utilities"] = mpb_utils
            added["macos_pkg_builder.utilities.signing"] = mpb_signing

        _ensure_stub("macos_pkg_builder", _setup_macos_pkg_builder)
        _ensure_stub("mac_signing_buddy")
        _ensure_stub("applescript")

    return added
