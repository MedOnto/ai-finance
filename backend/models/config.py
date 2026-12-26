from pydantic_settings import BaseSettings
from typing import List, Optional


class Settings(BaseSettings):
    # MySQL Configuration
    DB_HOST: str = "localhost"
    DB_PORT: int = 3306
    DB_USER: str = "your-db-user"
    DB_PASSWORD: str = "your-db-password"
    DB_NAME: str = "ai_finance"
    DB_CONNECTION_LIMIT: int = 10
    MYSQL_URL: str = "mysql+aiomysql://your-db-user:your-db-password@localhost:3306/ai_finance"

    # Neo4j Configuration
    NEO4J_URI: str = "neo4j://localhost:7687"
    NEO4J_USER: str = "neo4j"
    NEO4J_PASSWORD: str = "your-neo4j-password"
    NEO4J_DATABASE: str = "neo4j"
    NEO4J_URL: str = "bolt://localhost:7687"

    # Elasticsearch Configuration
    ELASTIC_URL: str = "http://localhost:9200"
    ELASTIC_USER: str = "elastic"
    ELASTIC_PASSWORD: str = "your-elastic-password"

    # Redis Configuration
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_PASSWORD: str = "your-redis-password"

    # MinIO Configuration
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET_FILE: str = "ai-kg-file"
    MINIO_BUCKET_IMAGE: str = "ai-kg-file"
    MINIO_SECURE: bool = False

    # Vector Model Configuration
    VECTOR_MODEL_NAME: str = "shibing624/text2vec-base-chinese"
    VECTOR_MODEL_CACHE_DIR: str = "./models"
    VECTOR_DIMENSION: int = 768

    # LLM Model Configuration
    LLM_API_URL: str = "http://localhost:11434/v1"
    LLM_API_KEY: str = "your-llm-api-key"
    LLM_MODEL: str = "Qwen2.5-14B-Instruct-1M"
    LLM_TEMPERATURE: float = 0.3

    # Vision Model Configuration
    VISION_API_URL: str = "http://localhost:11435/v1"
    VISION_API_KEY: str = "your-vision-api-key"
    VISION_MODEL: str = "Qwen2.5-VL-32B-Instruct"

    # General Settings
    SECRET_KEY: str = "your-secret-key-here"
    ALLOWED_ORIGINS: str = "http://localhost:5173,http://localhost:3000"

    # v12.2: 启动时是否自动 seed（开发环境可开启；生产严禁开启）
    SEED_ON_START: bool = False
    SEED_FORCE_RELOAD: bool = False  # True 时清表重建；False 时仅增量（已有数据保留）

    # 试用就绪：部署模式与 AI 写入开关
    # demo=演示全量 seed；trial=单中心试用；prod=生产
    DEPLOYMENT_MODE: str = "demo"
    # 试用中心（seed_trial_pack / 权限默认范围）
    TRIAL_CENTER_ID: str = "C001"
    TRIAL_EXPENSE_APPROVERS: str = ""
    TRIAL_FEATURES_BY_CENTER: dict[str, list[str]] = {}

    COMMITTEE_APPROVER_IDS: str = ""
    # 正式财务会签人。留空时沿用中心财务 BP 与集团财务角色；配置后只有名单内账号可以会签。
    FINANCE_REVIEWER_IDS: str = ""
    # AI 工具写操作；首轮试用环境固定关闭
    ENABLE_AI_WRITE: bool = True
    SCHEDULER_REQUIRE_REDIS: bool = False
    # 外部 Agent（如 Grok CFO bot）的只读 MCP 端点 /mcp；留空则不挂载
    MCP_BEARER_TOKEN: str = ""
    # 试用账号密码（未设置时 trial seed 会跳过该账号）
    TRIAL_PASSWORD_BUSINESS: str = ""
    TRIAL_PASSWORD_FINANCE_BP: str = ""
    TRIAL_PASSWORD_CENTER_LEAD: str = ""
    TRIAL_PASSWORD_COORDINATOR: str = ""

    @property
    def allowed_origins_list(self) -> List[str]:
        return [origin.strip() for origin in self.ALLOWED_ORIGINS.split(",") if origin.strip()]

    @property
    def is_trial_mode(self) -> bool:
        return self.DEPLOYMENT_MODE.strip().lower() == "trial"

    @property
    def trial_features(self) -> set[str]:
        if not self.is_trial_mode:
            return set()
        return {"ai_read", "analysis_read"}.intersection(self.TRIAL_FEATURES_BY_CENTER.get(self.TRIAL_CENTER_ID, []))

    @property
    def scheduler_requires_redis(self) -> bool:
        return self.SCHEDULER_REQUIRE_REDIS or self.DEPLOYMENT_MODE.strip().lower() == "prod"

    @property
    def ai_write_enabled(self) -> bool:
        return self.ENABLE_AI_WRITE and not self.is_trial_mode

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": True,
    }


settings = Settings()
