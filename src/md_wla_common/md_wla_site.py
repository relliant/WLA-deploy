"""Relocatable source/deployment paths and site settings; stdlib only."""
import json
import os
from pathlib import Path


def _source_root():
    """Return this module's checkout root, or None for a deployed tools/lib copy."""
    module = Path(__file__).resolve()
    candidate = module.parents[2]
    if (candidate / 'src/md_wla_common/md_wla_site.py').is_file():
        return candidate
    return None


def _deployed_root():
    """Return the legacy deployment root when imported from tools/lib."""
    module = Path(__file__).resolve()
    if len(module.parents) > 3 and module.parents[2].name == 'tools':
        return module.parents[3]
    return None


def _explicit_source_root():
    value = os.environ.get('MD_WLA_SOURCE_ROOT')
    if value is None:
        return None
    if not value.strip():
        raise ValueError('MD_WLA_SOURCE_ROOT must name an absolute checkout directory')
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError('MD_WLA_SOURCE_ROOT must be an absolute path: ' + value)
    path = path.resolve()
    markers = (path / 'src/md_wla_common/md_wla_site.py', path / 'entrypoints', path / 'web/viewer')
    if not all(marker.exists() for marker in markers):
        raise ValueError('MD_WLA_SOURCE_ROOT is not a complete checkout: ' + str(path))
    return path


SOURCE_ROOT = _explicit_source_root() or _source_root()
DEPLOYED_ROOT = _deployed_root()
# In a non-editable install this is the directory containing md_wla_common,
# md_wla_robot and md_wla_thor. It is code-only and is never an asset/site root.
INSTALLED_PACKAGE_ROOT = (Path(__file__).resolve().parent.parent
                          if SOURCE_ROOT is None and DEPLOYED_ROOT is None else None)


def _asset_root():
    explicit = os.environ.get('MD_WLA_ROOT')
    if explicit is not None:
        if not explicit.strip():
            raise ValueError('MD_WLA_ROOT must name an absolute existing directory')
        path = Path(explicit).expanduser()
        if not path.is_absolute():
            raise ValueError('MD_WLA_ROOT must be an absolute path: ' + explicit)
        path = path.resolve()
        if not path.is_dir():
            raise ValueError('MD_WLA_ROOT is not an existing directory: ' + str(path))
        return path
    inferred = SOURCE_ROOT or DEPLOYED_ROOT
    if inferred is None:
        raise ValueError('cannot infer MD WLA root from ' + str(Path(__file__).resolve())
                         + '; set MD_WLA_ROOT to an absolute existing directory')
    return inferred


# Assets, deploy/site.json, runtime, service state and experiments live here.  In a
# checkout this may deliberately differ from SOURCE_ROOT via MD_WLA_ROOT.
ROOT = _asset_root()


def tool_path(name, host):
    """Resolve a public Python/tool entry in a checkout or legacy tools delivery."""
    if not name or Path(name).name != name or host not in ('g1', 'thor'):
        raise ValueError('tool_path requires a basename and host g1 or thor')
    if SOURCE_ROOT is not None:
        path = SOURCE_ROOT / 'entrypoints' / host / name
    elif DEPLOYED_ROOT is not None:
        path = DEPLOYED_ROOT / 'tools' / name
    else:
        raise ValueError('entrypoint resource ' + name + ' is unavailable in this installed package; '
                         'set MD_WLA_SOURCE_ROOT to a complete checkout or run the installed module with -m')
    path = path.resolve()
    if not path.is_file():
        raise ValueError('entrypoint resource is missing: ' + str(path))
    return path


def viewer_static_root():
    """Resolve viewer code separately from ROOT's generated viewer assets."""
    explicit = os.environ.get('MD_WLA_VIEWER_STATIC')
    if explicit is not None:
        if not explicit.strip():
            raise ValueError('MD_WLA_VIEWER_STATIC must name an existing directory')
        path = Path(explicit).expanduser()
        if not path.is_absolute():
            raise ValueError('MD_WLA_VIEWER_STATIC must be an absolute path: ' + explicit)
        path = path.resolve()
    elif SOURCE_ROOT is not None:
        path = (SOURCE_ROOT / 'web/viewer').resolve()
    elif DEPLOYED_ROOT is not None:
        path = (DEPLOYED_ROOT / 'tools/web/viewer').resolve()
    else:
        raise ValueError('viewer static files are unavailable in this installed package; set '
                         'MD_WLA_VIEWER_STATIC or MD_WLA_SOURCE_ROOT')
    if not path.is_dir():
        raise ValueError('viewer static directory is missing: ' + str(path))
    return path


def hand_mapping_path():
    """Resolve the confirmed mapping without coupling assets to source location."""
    explicit = os.environ.get('MD_WLA_HAND_MAPPING')
    if explicit is not None:
        if not explicit.strip():
            raise ValueError('MD_WLA_HAND_MAPPING must name an existing file')
        path = Path(explicit).expanduser()
        if not path.is_absolute():
            raise ValueError('MD_WLA_HAND_MAPPING must be an absolute path: ' + explicit)
        return path.resolve()
    if SOURCE_ROOT is not None:
        return (SOURCE_ROOT / 'deploy/logs/diagnose/md_wla_brainco_hand_mapping.json').resolve()
    if DEPLOYED_ROOT is not None:
        return (DEPLOYED_ROOT / 'tools/md_wla_brainco_hand_mapping.json').resolve()
    raise ValueError('confirmed hand mapping is unavailable in this installed package; set '
                     'MD_WLA_HAND_MAPPING or MD_WLA_SOURCE_ROOT')


def hand_python(root=None):
    """Return the hand-runtime interpreter path, never its resolved target.

    A venv's bin/python is a symlink to the base CPython, and CPython locates
    pyvenv.cfg beside the path it was invoked with. Resolving that symlink
    therefore starts the base interpreter with the base prefix: the hand venv's
    site-packages (pyzmq, msgpack, revo2_control) disappear, and every probe run
    with it fails as if the service were broken. `-I` in those probes removes
    every other fallback, so the unresolved path is the only correct argv.
    """
    root = Path(ROOT if root is None else root)
    explicit = os.environ.get('MD_WLA_G1_HAND_PYTHON')
    if explicit is not None:
        if not explicit.strip():
            raise ValueError('MD_WLA_G1_HAND_PYTHON must name an absolute interpreter')
        path = Path(explicit).expanduser()
        if not path.is_absolute():
            raise ValueError('MD_WLA_G1_HAND_PYTHON must be an absolute path: ' + explicit)
        return path
    checkout_venv = root / '.venv-md-wla-g1-hand/bin/python'
    if checkout_venv.is_file():
        return checkout_venv
    return root / 'runtime/hand/venv/bin/python'


def settings():
    path = ROOT / 'deploy/site.json'
    if not path.is_file():
        return {}
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError('deploy/site.json must be an object')
    return value
