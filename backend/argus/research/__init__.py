"""The Argus Lab: registered experiments, run repeatedly, that report only results traceable to
stored trials (docs/concepts/lab.md).

The package is optional. Nothing outside it imports it unless ``ARGUS_LAB_ENABLED`` is set, and the
modules that need numpy, scipy or pyarrow (the ``lab`` dependency group) import them when used.
"""
