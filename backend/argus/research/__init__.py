"""The Argus Lab: registered experiments, run repeatedly, that report only results traceable to
stored trials (docs/concepts/lab.md).

The package is optional. Outside it only the tables are imported (``argus.db.models`` registers them,
so the schema is the same on every install). They need nothing but SQLAlchemy; numpy, scipy and
pyarrow (the ``lab`` dependency group) are needed only by the modules that compute.
"""
