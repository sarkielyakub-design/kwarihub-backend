
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    # ==========================
    # Application
    # ==========================
    APP_NAME: str = "KWARIHUB"
    APP_VERSION: str = "1.0.0"

    DEBUG: bool = True
    HOST: str = "127.0.0.1"
    PORT: int = 8000

    # ==========================
    # Database
    # ==========================
    DATABASE_URL: str

    # ==========================
    # Authentication
    # ==========================
    SECRET_KEY: str
    ALGORITHM: str = "HS256"

    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    EMAIL_VERIFICATION_REQUIRED: bool = False

    # ==========================
    # File Upload
    # ==========================
    STORAGE_PATH: str = "storage"
    PRODUCT_IMAGE_PATH: str = "storage/products"
    AVATAR_PATH: str = "storage/avatars"

    # ==========================
    # Email
    # ==========================
    MAIL_HOST: str = "smtp.gmail.com"
    MAIL_PORT: int = 587

    MAIL_USERNAME: str
    MAIL_PASSWORD: str
    MAIL_FROM: str

    MAIL_FROM_NAME: str = "KWARIHUB"

    MAIL_TLS: bool = True
    MAIL_SSL: bool = False

    # ==========================
    # Celery
    # ==========================
    CELERY_BROKER_URL: str = "redis://127.0.0.1:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://127.0.0.1:6379/0"

    # ==========================
    # Paystack Payment Gateway
    # ==========================
    PAYSTACK_BASE_URL: str = "https://api.paystack.co"

    PAYSTACK_SECRET_KEY: Optional[str] = None
    PAYSTACK_PUBLIC_KEY: Optional[str] = None

    # ==========================
    # Monnify Configuration
    # Preserved for existing bank-account features
    # ==========================
    MONNIFY_BASE_URL: str = "https://sandbox.monnify.com"

    MONNIFY_API_KEY: Optional[str] = None
    MONNIFY_SECRET_KEY: Optional[str] = None
    MONNIFY_CONTRACT_CODE: Optional[str] = None

    # ==========================
    # Payment Settings
    # ==========================
    PAYMENT_PROVIDER: str = "PAYSTACK"

    PAYMENT_EXPIRY_MINUTES: int = Field(
        default=30,
        ge=1,
        le=1440,
    )

    CURRENCY: str = "NGN"

    # ==========================
    # Frontend
    # ==========================
    FRONTEND_URL: str = "http://localhost:3000"

    # ==========================
    # Redis
    # ==========================
    REDIS_HOST: str = "127.0.0.1"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: Optional[str] = None

    # ==========================
    # Pydantic Settings
    # ==========================
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )


settings = Settings()
