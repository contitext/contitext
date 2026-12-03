"""Stable deployment identity supplied by Core migrations, not endpoint names."""
from uuid import UUID, uuid4
from sqlalchemy import select
from contitext.models import CoreInstance


def instance_id(factory):
    with factory() as session:
        value = session.scalar(select(CoreInstance.instance_id).where(CoreInstance.singleton == 1))
        if value is None:
            raise RuntimeError('instance identity is missing; apply Core migrations')
        return value


def fork_instance(factory, expected):
    """Assign a new identity to an offline independent database clone.

    This is a trusted operator action. All serving processes must be stopped;
    their authenticated catalogs cache the deployment identity at startup.
    """
    expected = UUID(expected)
    with factory.begin() as session:
        row = session.scalar(select(CoreInstance).where(CoreInstance.singleton == 1).with_for_update())
        if row is None or row.instance_id != expected:
            raise ValueError('instance confirmation does not match; no identity changed')
        row.instance_id = uuid4()
        return row.instance_id
