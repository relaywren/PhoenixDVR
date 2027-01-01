"""Development/standalone import of the installed mapped-stream runtime."""
import importlib.util
from pathlib import Path
import sys

def load_runtime():
    name='phoenix_stream_runtime'
    if name in sys.modules:return sys.modules[name]
    source=Path(__file__).resolve().parents[1]/'boot/rootfs/usr/local/sbin/phoenix-stream-runtime.py'
    if not source.is_file():source=Path('/usr/local/sbin/phoenix-stream-runtime.py')
    spec=importlib.util.spec_from_file_location(name,source)
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module
    try:spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name,None)
        raise
    return module

_runtime=load_runtime()
globals().update({name:value for name,value in vars(_runtime).items() if not name.startswith('_')})
