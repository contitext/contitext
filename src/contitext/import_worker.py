"""Bounded activation worker with durable jobs and no persisted bearer secrets."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import threading
import time
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from contitext.auth import GrantDeniedError, ProjectNotFoundError, credential_identity
from contitext.imports import ImportConflict, ImportJobChanged, ImportService
from contitext.limits import ResourceLimitError
from contitext.packages import PackageError
from contitext.models import Credential, Principal, ProjectImport

log = logging.getLogger(__name__)


class ImportWorker:
    def __init__(self, factory):
        self.factory = factory
        self.service = ImportService(factory)
        self.instance_id = uuid4().hex
        self.pending = {}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = None

    def submit(self, identity, import_id, *, expires_at=None):
        # Database grants can be revalidated after a restart. External tokens and
        # configuration credentials require a fresh authenticated activation
        # request after a restart or a short queue lease expires.
        if identity.credential_kind == 'database':
            self.wake.set()
            return
        now = time.time()
        expires = min(now + 60, expires_at) if expires_at is not None else now + 60
        with self.lock:
            self.pending = {key: value for key,value in self.pending.items() if value[1] > now}
            if len(self.pending) >= 1024 and import_id not in self.pending:
                # The durable job remains recoverable through another POST.
                return
            self.pending[import_id] = (identity, expires)
        self.wake.set()

    def _identity(self, item):
        reference = item.activation_identity or {}
        if reference.get('credential_kind') == 'database' and reference.get('credential_id'):
            with self.factory() as session:
                principal = session.get(Principal, item.creator_principal_id)
                credential = session.get(Credential, UUID(reference['credential_id']))
                if principal is not None and credential is not None and credential.principal_id == principal.id:
                    return credential_identity(principal, credential, resource=reference.get('resource'))
            return None
        with self.lock:
            entry = self.pending.pop(item.id, None)
        return entry[0] if entry and entry[1] > time.time() else None

    def run_once(self):
        from contitext.service import WriterFencedError
        try:
            self.service._writable()
        except WriterFencedError:
            return
        with self.factory() as session:
            items = list(session.scalars(select(ProjectImport).where(ProjectImport.state == 'activating')
                .order_by(ProjectImport.updated_at, ProjectImport.id).limit(32)))
        for item in items:
            if self.stop.is_set():
                return
            reference = item.activation_identity or {}
            if (reference.get('credential_kind') != 'database' and reference.get('worker_id') not in (None, self.instance_id)
                    and reference.get('lease_expires_at', 0) > time.time()):
                continue  # A live lease belongs to a different API worker.
            # A session advisory lock coordinates separate API worker processes.
            with self.factory().get_bind().connect() as connection:
                key = f'contitext:import-worker:{item.id}'
                locked = connection.scalar(text('SELECT pg_try_advisory_lock(hashtextextended(:key,0))'), {'key': key})
                connection.commit()
                if not locked:
                    continue
                try:
                    identity = self._identity(item)
                    if identity is None:
                        # The queue commit precedes publication of an in-memory
                        # external/config lease. Allow that handoff to finish.
                        if (datetime.now(timezone.utc) - item.updated_at).total_seconds() >= 5:
                            self._failed(item.id, 'reauthentication_required', reference)
                    else:
                        try:
                            self.service.activate(identity, item.id, expected_identity=reference)
                        except (WriterFencedError, ImportJobChanged):
                            pass  # Preserve the queued job across maintenance.
                        except Exception as error:
                            # Do not copy arbitrary SQL, package content, tokens
                            # or exception text into logs or public receipts.
                            if isinstance(error, (GrantDeniedError, ProjectNotFoundError)):
                                reason = 'import_authority_revoked'
                            elif isinstance(error, ResourceLimitError):
                                reason = error.code
                            elif isinstance(error, ImportConflict):
                                # Domain conflicts contain only fixed text and
                                # validated UUIDs, never event payloads or SQL.
                                reason = str(error)
                            elif isinstance(error, PackageError):
                                reason = 'import_verification_failed'
                            else:
                                reason = 'import_storage_unavailable'
                            self._failed(item.id, reason, reference)
                finally:
                    connection.execute(text('SELECT pg_advisory_unlock(hashtextextended(:key,0))'), {'key': key})
                    connection.commit()

    def _failed(self, import_id, reason, reference):
        with self.factory.begin() as session:
            item = session.scalar(select(ProjectImport).where(ProjectImport.id == import_id).with_for_update())
            if item is not None and item.state == 'activating' and item.activation_identity == reference:
                item.state = 'verified'
                item.activation_identity = None
                item.last_error = reason

    def _run(self):
        while not self.stop.is_set():
            try:
                self.run_once()
            except SQLAlchemyError:
                log.warning('Import activation database unavailable; durable jobs will be retried.')
            self.wake.wait(2)
            self.wake.clear()

    @asynccontextmanager
    async def lifespan(self):
        self.stop.clear()
        self.thread = threading.Thread(target=self._run, name='contitext-import-worker', daemon=True)
        self.thread.start()
        try:
            yield
        finally:
            self.stop.set()
            self.wake.set()
            # Shutdown does not wait for a large activation. A process exit rolls
            # its transaction back and another worker recovers the durable job.
            import anyio
            await anyio.to_thread.run_sync(lambda: self.thread.join(timeout=1))
