import asyncio
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models import FDR, Institution, User
from app.services.admin_rules_service import append_version, create_rule
from app.services.validation_service import (
    current_validation_policy,
    validate_fdr,
)


def test_latest_admin_validation_policy_is_versioned_and_applied_deterministically():
    async def run():
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:", poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with factory() as session:
            institution = Institution(
                aicte_id="POLICY-TEST", name="Policy College", state="Delhi",
                head_name="Principal", contact_email="policy@example.test",
                contact_phone="9000000000", status="active",
            )
            actor = User(
                email="policy-admin@example.test", full_name="Policy Admin",
                password_hash="x", role="admin", status="active", is_active=True,
            )
            session.add_all([institution, actor])
            await session.flush()
            fdr = FDR(
                institution_id=institution.id, fdr_number="POLICY-123456",
                bank_name="SBI", branch="Main", amount=Decimal("500"),
                issue_date=date.today() - timedelta(days=1),
                maturity_date=date.today() + timedelta(days=365),
                status="submitted", trust_badge="self_declared",
                declared_data={
                    "fdr_number": "POLICY-123456", "bank_name": "SBI",
                    "amount": "500", "issue_date": date.today().isoformat(),
                    "maturity_date": (date.today() + timedelta(days=365)).isoformat(),
                    "holder": "Policy College",
                },
            )
            session.add(fdr)
            await session.flush()

            created = await create_rule(session, actor, "fdr_validation",
                "Deterministic FDR validation", {
                    "required_declared": ["fdr_number"],
                    "minimum_amount": "1000",
                    "maximum_amount": "10000",
                    "reject_past_maturity": False,
                    "supported_demo_banks": ["sbi"],
                })
            await append_version(session, actor, created["id"], {
                "required_declared": ["fdr_number", "bank_name"],
                "minimum_amount": "1000",
                "maximum_amount": "10000",
                "reject_past_maturity": False,
                "supported_demo_banks": ["sbi"],
            })

            policy, version = await current_validation_policy(session)
            result = await validate_fdr(
                session, fdr, policy=policy, policy_version=version,
                today=date.today(),
            )
            assert version == "fdr_validation-v2"
            assert result.rule_version.endswith(":fdr_validation-v2")
            assert result.required_fields_missing == []
            assert any(item.rule_id == "amount_policy" for item in result.discrepancies)
        await engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize("invalid", [
    {"required_declared": ["made_up_field"]},
    {"minimum_amount": "-1"},
    {"maximum_amount": "100", "minimum_amount": "100"},
    {"reject_past_maturity": "false"},
    {"supported_demo_banks": ["real_bank"]},
    {"unrecognized_switch": True},
])
def test_invalid_active_policy_fails_closed(invalid):
    async def run():
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:", poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with factory() as session:
            actor = User(
                email="bad-policy-admin@example.test", full_name="Admin",
                password_hash="x", role="admin", status="active", is_active=True,
            )
            session.add(actor)
            await session.flush()
            await create_rule(session, actor, "fdr_validation", "Invalid policy", invalid)
            with pytest.raises(ValueError):
                await current_validation_policy(session)
        await engine.dispose()

    asyncio.run(run())
