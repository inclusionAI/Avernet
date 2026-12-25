from ._base import (
    BAAS_ORM_MODULES,
    BAAS_OWNED_TABLES,
    EXTERNALLY_OWNED_TABLES,
    Base,
)
from ._enums import PluginDatabaseType
from ._mysqlconnector_compat import disable_mysql_connector_script_splitting
from ._protocols import ConnectionProvider, DataSourcePlugin

# Install before any database plugin builds a mysql-connector engine.  Both
# community and enterprise SQLAlchemy plugins import this SPI package.
disable_mysql_connector_script_splitting()

__all__ = [
    "BAAS_ORM_MODULES",
    "BAAS_OWNED_TABLES",
    "EXTERNALLY_OWNED_TABLES",
    "Base",
    "ConnectionProvider",
    "DataSourcePlugin",
    "PluginDatabaseType",
]
