"""读取项目配置。

配置来自仓库根目录的 .env 文件。其他模块只从这里导入 settings，
不要在其他地方直接读取环境变量。
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# 仓库根目录。本文件位于 backend/app/config.py，往上三级就是根目录。
BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """项目的全部配置项。

    字段名与 .env 中的配置项名称对应，不区分大小写，
    例如 DEEPSEEK_API_KEY 对应 deepseek_api_key。
    没有默认值的字段必须在 .env 中填写，否则启动时会报错。
    """

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 云端服务密钥
    deepseek_api_key: str
    dashscope_api_key: str
    dashscope_workspace_id: str = ""

    # 数据库连接地址，使用 psycopg 驱动的写法
    database_url: str
    test_database_url: str

    # 模型名称
    chat_model: str = "deepseek-flash"
    embedding_model: str = "qwen3.7-text-embedding-flash"
    tts_model: str = "qwen-audio-3.0-tts-flash"
    tts_voice: str = ""

    # 站点与运行参数
    site_origin: str = "http://localhost:5173"
    session_ttl_hours: int = 24
    data_dir: str = "data"

    @staticmethod
    def _to_plain_url(url: str) -> str:
        """去掉连接地址中 SQLAlchemy 的驱动标记。

        业务代码通过 SQLAlchemy 连接，地址以 postgresql+psycopg:// 开头。
        迁移工具和检查点保存器直接使用 psycopg，地址要以 postgresql:// 开头。
        """
        return url.replace("postgresql+psycopg://", "postgresql://", 1)

    @property
    def checkpoint_db_url(self) -> str:
        """检查点保存器和迁移工具使用的连接地址。"""
        return self._to_plain_url(self.database_url)

    @property
    def checkpoint_test_db_url(self) -> str:
        """测试时检查点保存器和迁移工具使用的连接地址。"""
        return self._to_plain_url(self.test_database_url)

    @property
    def data_path(self) -> Path:
        """数据目录的完整路径。"""
        return BASE_DIR / self.data_dir


settings = Settings()
