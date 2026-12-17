"""People, Organizations, Relationships & Commitment auto-linking (PRD §11, TRD §8.2, E2E #2)."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.infrastructure.models import OngoingItem, Organization, Person, Relationship, Task


def _merge_text(existing: str | None, addition: str | None) -> str | None:
    """Append distinct non-empty text details without duplicating substrings."""
    add = (addition or "").strip()
    cur = (existing or "").strip()
    if not add:
        return cur or None
    if not cur:
        return add
    if add.lower() in cur.lower():
        return cur
    if cur.lower() in add.lower():
        return add
    return f"{cur}; {add}"


def upsert_organization(
    db: Session,
    *,
    name: str,
    org_type: str | None = None,
    role: str | None = None,
) -> tuple[Organization, bool]:
    """Find organization case-insensitively and merge org_type/role details."""
    clean_name = name.strip()
    org = db.query(Organization).filter(Organization.name.ilike(clean_name)).first()
    if org is not None:
        if org_type and (not org.org_type or org.org_type == "organization"):
            org.org_type = org_type.strip()
        merged_role = _merge_text(org.role, role)
        if merged_role:
            org.role = merged_role
        db.flush()
        return org, False

    org = Organization(
        name=clean_name,
        org_type=(org_type.strip() if org_type else None) or "organization",
        role=role.strip() if role else None,
    )
    db.add(org)
    db.flush()
    return org, True


def upsert_person(
    db: Session,
    *,
    name: str,
    role_or_relation: str | None = None,
    notes: str | None = None,
    organization_name: str | None = None,
    relation_type: str | None = None,
    context_notes: str | None = None,
) -> tuple[Person, bool]:
    """Find person case-insensitively, merge role/notes, and optionally link to an organization."""
    clean_name = name.strip()
    person = db.query(Person).filter(Person.name.ilike(clean_name)).first()
    created = False
    if person is not None:
        merged_role = _merge_text(person.role_or_relation, role_or_relation)
        if merged_role:
            person.role_or_relation = merged_role
        merged_notes = _merge_text(person.notes, notes)
        if merged_notes:
            person.notes = merged_notes
    else:
        created = True
        person = Person(
            name=clean_name,
            role_or_relation=role_or_relation.strip() if role_or_relation else None,
            notes=notes.strip() if notes else None,
        )
        db.add(person)
        db.flush()

    if organization_name and organization_name.strip():
        org, _ = upsert_organization(db, name=organization_name.strip())
        rel = (
            db.query(Relationship)
            .filter(Relationship.person_id == person.id, Relationship.organization_id == org.id)
            .first()
        )
        rel_type = (relation_type or role_or_relation or "member").strip()[:64]
        note_text = context_notes or notes
        if rel is not None:
            if rel.relation_type in {"member", "collaborator", ""}:
                rel.relation_type = rel_type
            elif rel_type.lower() not in (rel.relation_type or "").lower():
                rel.relation_type = (_merge_text(rel.relation_type, rel_type) or rel_type)[:64]
            rel.context_notes = _merge_text(rel.context_notes, note_text)
        else:
            db.add(
                Relationship(
                    person_id=person.id,
                    organization_id=org.id,
                    relation_type=rel_type,
                    context_notes=note_text.strip() if note_text else None,
                )
            )
    db.flush()
    return person, created


def get_or_create_person(
    db: Session,
    *,
    name: str,
    role_or_relation: str | None = None,
    notes: str | None = None,
) -> Person:
    cleaned = name.strip()
    existing = db.query(Person).filter(Person.name.ilike(cleaned)).first()
    if existing is not None:
        return existing
    p = Person(name=cleaned, role_or_relation=role_or_relation, notes=notes)
    db.add(p)
    db.flush()
    return p


def get_or_create_organization(
    db: Session,
    *,
    name: str,
    org_type: str | None = None,
    role: str | None = None,
) -> Organization:
    cleaned = name.strip()
    existing = db.query(Organization).filter(Organization.name.ilike(cleaned)).first()
    if existing is not None:
        return existing
    org = Organization(name=cleaned, org_type=org_type, role=role)
    db.add(org)
    db.flush()
    return org


def create_relationship(
    db: Session,
    *,
    person_id: str | None = None,
    organization_id: str | None = None,
    relation_type: str = "collaborator",
    context_notes: str | None = None,
) -> Relationship:
    rel = Relationship(
        person_id=person_id,
        organization_id=organization_id,
        relation_type=relation_type,
        context_notes=context_notes,
        provenance="user_report",
    )
    db.add(rel)
    db.flush()
    return rel


def resolve_commitment_links(
    db: Session,
    *,
    counterparty: str | None = None,
    text: str = "",
) -> dict[str, str | None]:
    """
    Resolve person_id, organization_id, and ongoing_item_id for a commitment.
    Matches existing Organizations, People, and active OngoingItems mentioned in counterparty/text.
    """
    haystack = f"{counterparty or ''} {text}".lower()
    person_id: str | None = None
    organization_id: str | None = None
    ongoing_item_id: str | None = None

    # Match existing organizations
    orgs = db.query(Organization).all()
    for org in orgs:
        if org.name.lower() in haystack:
            organization_id = org.id
            break

    # Match existing people
    people = db.query(Person).all()
    for person in people:
        if person.name.lower() in haystack:
            person_id = person.id
            break

    # If counterparty is named and matched neither an existing org nor person, create a Person record
    if counterparty and counterparty.strip() and person_id is None and organization_id is None:
        cp = counterparty.strip()
        if any(tok in cp.lower() for tok in ("society", "club", "team", "org", "department", "committee", "css", "acm")):
            org = get_or_create_organization(db, name=cp)
            organization_id = org.id
        else:
            p = get_or_create_person(db, name=cp)
            person_id = p.id

    # Match active OngoingItems by name or associated people/orgs
    active_ongoing = db.query(OngoingItem).filter(OngoingItem.status == "active").all()
    for item in active_ongoing:
        if item.name.lower() in haystack:
            ongoing_item_id = item.id
            break
        if any(o.lower() in haystack for o in (item.associated_orgs or [])):
            ongoing_item_id = item.id
            break
        if any(p.lower() in haystack for p in (item.associated_people or [])):
            ongoing_item_id = item.id
            break

    return {
        "person_id": person_id,
        "organization_id": organization_id,
        "ongoing_item_id": ongoing_item_id,
    }


def list_people_with_commitments(db: Session) -> list[dict[str, Any]]:
    people = db.query(Person).order_by(Person.name.asc()).all()
    orgs_by_id = {o.id: o.name for o in db.query(Organization).all()}
    out = []
    for p in people:
        tasks = db.query(Task).filter(Task.person_id == p.id).all()
        rels = db.query(Relationship).filter(Relationship.person_id == p.id).all()
        out.append(
            {
                "id": p.id,
                "name": p.name,
                "role_or_relation": p.role_or_relation,
                "notes": p.notes,
                "relationships": [
                    {
                        "id": r.id,
                        "organization_id": r.organization_id,
                        "organization_name": orgs_by_id.get(r.organization_id) if r.organization_id else None,
                        "relation_type": r.relation_type,
                        "context_notes": r.context_notes,
                    }
                    for r in rels
                ],
                "commitments_open": sum(1 for t in tasks if t.status in {"open", "in_progress"}),
                "commitments_completed": sum(1 for t in tasks if t.status == "completed"),
                "commitments_renegotiated": sum(1 for t in tasks if t.status == "renegotiated"),
            }
        )
    return out


def list_organizations_with_commitments(db: Session) -> list[dict[str, Any]]:
    orgs = db.query(Organization).order_by(Organization.name.asc()).all()
    out = []
    for o in orgs:
        tasks = db.query(Task).filter(Task.organization_id == o.id).all()
        out.append(
            {
                "id": o.id,
                "name": o.name,
                "org_type": o.org_type,
                "role": o.role,
                "commitments_open": sum(1 for t in tasks if t.status in {"open", "in_progress"}),
                "commitments_completed": sum(1 for t in tasks if t.status == "completed"),
            }
        )
    return out
