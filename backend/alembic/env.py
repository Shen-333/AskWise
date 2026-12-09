"""Alembic 迁移环境。

连接地址来自 app.config 的 settings，alembic.ini 中不保存连接地址，
这样数据库密码不会进入仓库。

所有迁移命令都要在 backend/ 目录下执行，例如：
    ../.venv/Scripts/alembic.exe current
"""

from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context

from app.config import settings
from app.db.models import Base

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 业务模型的元数据。新增业务表时，在 app.db.models 中定义，
# 自动生成迁移脚本时会用到它。
target_metadata = Base.metadata

# 检查点保存器自己创建和管理的表，表名以此开头，不由 Alembic 管理。
CHECKPOINT_TABLE_PREFIX = "checkpoint"


def include_name(name, type_, parent_names):
    """生成迁移脚本时排除检查点相关的表。"""
    if type_ == "table" and name.startswith(CHECKPOINT_TABLE_PREFIX):
        return False
    return True


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to
    the script output.

    """
    url = settings.checkpoint_db_url
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_name=include_name,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = create_engine(settings.checkpoint_db_url, poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_name=include_name,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
