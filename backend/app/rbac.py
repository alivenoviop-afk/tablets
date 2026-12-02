"""Роли, режимы опекуна и проверки доступа.

Роли:
    patient    — видит только себя;
    guardian   — одиночный режим (org_id is None): ровно одного своего пациента;
    guardian   — корпоративный: пациента внутри своей организации;
    staff      — пациентов своего отделения/организации;
    org_admin  — управление организацией + видит всех её пациентов.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from fastapi import HTTPException
from sqlalchemy.orm import Session

from .db import GuardianPatient, Membership, User

ORG_ROLE = "org_admin"
ORG_ROLES = ("patient", "guardian", "staff", "org_admin")


class Role(str, Enum):
    PATIENT = "patient"
    GUARDIAN = "guardian"
    STAFF = "staff"
    ORG_ADMIN = "org_admin"


_RANK = {
    Role.ORG_ADMIN.value: 4,
    Role.STAFF.value: 3,
    Role.GUARDIAN.value: 2,
    Role.PATIENT.value: 1,
}


@dataclass(frozen=True)
class Actor:
    user_id: str
    username: str
    role: Role
    org_id: str | None = None
    patients: tuple[str, ...] = ()

    @property
    def in_org(self) -> bool:
        return self.org_id is not None


def load_actor(
    db: Session,
    user_id: str,
    username: str | None = None,
    preferred_role: str | None = None,
) -> Actor:
    """Собрать актёра. Если указана preferred_role (сайт), берём её."""
    rows = db.query(Membership).filter(Membership.user_id == user_id).all()
    if preferred_role:
        matching = [r for r in rows if r.role == preferred_role]
        if matching:
            best = max(matching, key=lambda r: _RANK.get(r.role, 0))
            links = db.query(GuardianPatient.guardian_id, GuardianPatient.patient_id).filter(
                GuardianPatient.guardian_id == user_id
            ).all()
            return Actor(
                user_id=user_id,
                username=username or "",
                role=Role(best.role),
                org_id=best.org_id,
                patients=tuple(link.patient_id for link in links),
            )
    org_rows = [r for r in rows if r.org_id]
    if org_rows:
        best = max(org_rows, key=lambda r: _RANK.get(r.role, 0))
        role, org_id = Role(best.role), best.org_id
    elif rows:
        role, org_id = Role(rows[0].role), rows[0].org_id
    else:
        role, org_id = Role.PATIENT, None

    links = db.query(GuardianPatient.guardian_id, GuardianPatient.patient_id).filter(
        GuardianPatient.guardian_id == user_id
    ).all()
    return Actor(
        user_id=user_id,
        username=username or "",
        role=role,
        org_id=org_id,
        patients=tuple(link.patient_id for link in links),
    )


def _patient_in_org(db: Session, org_id: str, patient_id: str) -> bool:
    return (
        db.query(Membership)
        .filter(
            Membership.org_id == org_id,
            Membership.user_id == patient_id,
            Membership.role == Role.PATIENT.value,
        )
        .count()
        > 0
    )


def visible_patients(db: Session, actor: Actor) -> set[str]:
    if actor.role is Role.PATIENT:
        return {actor.user_id}
    if actor.in_org:
        # Пациент в организации видит только себя — проверка роли обязательна,
        # иначе любой член клиники читает всех пациентов.
        if actor.role is Role.PATIENT:
            return {actor.user_id}
        rows = (
            db.query(Membership.user_id)
            .filter(Membership.org_id == actor.org_id, Membership.role == Role.PATIENT.value)
            .all()
        )
        return {r.user_id for r in rows}
    if actor.role is Role.GUARDIAN:
        return set(actor.patients)
    return set()


def can_view_patient(db: Session, actor: Actor, patient_id: str | None) -> bool:
    if not patient_id:
        return False
    if actor.user_id == patient_id:
        return True
    # Пациент никогда не читает чужие данные, даже состоя в организации.
    if actor.role is Role.PATIENT:
        return False
    if actor.in_org:
        return _patient_in_org(db, actor.org_id, patient_id)
    if actor.role is Role.GUARDIAN:
        return patient_id in actor.patients
    return False


def can_manage_patient(db: Session, actor: Actor, patient_id: str | None) -> bool:
    """Запись и удаление: строже просмотра.

    Смотреть может персонал организации и свой опекун;
    менять/удалять аккаунт пациента — только они, пациенты и посторонние нет.
    """
    if not patient_id or actor.role is Role.PATIENT:
        return False
    if actor.user_id == patient_id:
        return False  # себя менять/удалять нужно через «Мой аккаунт»
    return can_view_patient(db, actor, patient_id)


def can_manage_org(actor: Actor, org_id: str) -> bool:
    return actor.role is Role.ORG_ADMIN and actor.org_id == org_id


def can_view_org(db: Session, actor: Actor, org_id: str) -> bool:
    if actor.org_id != org_id:
        return False
    return actor.role in {Role.STAFF, Role.GUARDIAN, Role.ORG_ADMIN}


def ensure(condition: bool, detail: str, status: int = 403) -> None:
    if not condition:
        raise HTTPException(status_code=status, detail=detail)


def usernames_for(db: Session, user_ids: set[str]) -> dict[str, str]:
    if not user_ids:
        return {}
    rows = db.query(User.id, User.username).filter(User.id.in_(user_ids)).all()
    return {r.id: r.username for r in rows}
