# app/auth/models.py
from datetime import datetime
from ipaddress import IPv4Address, IPv6Address

from sqlalchemy import DateTime, ForeignKey, func, String, Boolean
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.core.models.base_model import Base
from typing import Optional, Union

# from fastapi_user_auth.auth.models import Role as ARole, CasbinRule as ACasbinRule, LoginHistory as ALoginHistory


class User(Base):
    __tablename__ = "users"

    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    email: Mapped[Optional[str]] = mapped_column(String(100), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False)
    delete_time: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, default=None
    )
    # devices = relationship(
    #     "Device", back_populates="user", cascade="all, delete-orphan", lazy="select"
    # )

    def __repr__(self):
        return f"<User(id={self.id}, username='{self.username}')>"


"""
class Device(Base):
    __tablename__ = "devices"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("categories.id"), nullable=False, index=True
    )
    user: Mapped["User"] = relationship(back_populates="devices", lazy="select")
    device_name: Mapped[str] = mapped_column(String(250), index=True)
    device_fingerprint: Mapped[str] = mapped_column(
        String(255), unique=True, index=True, nullable=False
    )
    last_ip: Mapped[Optional[Union[IPv4Address, IPv6Address]]] = mapped_column(
        INET, nullable=True
    )
    last_user_agent: Mapped[Optional[str]] = mapped_column(nullable=True)
    last_login: Mapped[Optional[datetime]] = mapped_column(nullable=True)

    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
"""

"""
CREATE TABLE devices (
    id SERIAL PRIMARY KEY,
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    device_name VARCHAR(255)   -- Например: "Chrome на Windows"
    device_fingerprint VARCHAR(255) UNIQUE NOT NULL, -- Хэш браузера
    last_ip INET,
    last_user_agent TEXT,
    last_login TIMESTAMP,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT NOW()
);
"""
