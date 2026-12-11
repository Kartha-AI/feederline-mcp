# Test plug-in

`feederline_dummy_plugin` is a tool plug-in used only by `tests/golden/test_plugins.py`. Its `.dist-info` directory
makes `importlib.metadata` discover the `feederline_mcp.tools` entry point when this directory is on `sys.path`, the
same way an installed package would be discovered. It is not installed into the project environment.
