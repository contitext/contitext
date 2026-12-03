"""Executable consumer acceptance contract, deliberately not a product service.

The test harness supplies identities obtained from real authenticators. Production
consumers authenticate their own recipient session and each approver credential;
serializing PrincipalIdentity and trusting user JSON is not authentication. Pending
invitations, cancellation and delivery remain outside Core.
"""
from dataclasses import dataclass
from datetime import datetime,timezone
from threading import RLock
from uuid import UUID

from contitext.management_v1 import MembershipChange,ProjectAccessChange


class InvitationRejected(PermissionError):pass
class PartialAcceptance(RuntimeError):pass


@dataclass(frozen=True)
class Invitation:
    id: UUID
    recipient_id: UUID
    workspace: str
    project: str
    role: str
    expires_at: datetime
    membership_operation: UUID
    project_operation: UUID
    approved_membership_revision: UUID
    approved_access_revision: UUID
    workspace_approver_id: UUID
    project_approver_id: UUID


class ConsumerFixture:
    def __init__(self,core):
        self.core=core
        self.cancelled=set()
        self.receipts={}
        self._lock=RLock()

    def cancel(self,invitation):
        with self._lock:self.cancelled.add(invitation.id)

    def _pending(self,invitation,recipient):
        if (recipient.principal_id!=invitation.recipient_id or invitation.id in self.cancelled
                or invitation.expires_at.tzinfo is None or invitation.expires_at<=datetime.now(timezone.utc)):
            raise InvitationRejected('invitation recipient, expiry or cancellation is invalid')
        if invitation.role not in {'reader','writer','owner'}:
            raise InvitationRejected('invalid approved role')

    def accept(self,invitation,recipient,workspace_approver,project_approver,*,stop_after_membership=False,lose_membership_ack=False):
        with self._lock:
            self._pending(invitation,recipient)
            if (workspace_approver.principal_id!=invitation.workspace_approver_id
                    or project_approver.principal_id!=invitation.project_approver_id):
                raise InvitationRejected('approval actor does not match')
            admission=MembershipChange(operation_id=invitation.membership_operation,
                expected_membership_revision=invitation.approved_membership_revision,
                principal_id=invitation.recipient_id,role='member')
            member=self.core.change_member(workspace_approver,invitation.workspace,admission)
            if lose_membership_ack:raise PartialAcceptance('membership outcome unknown; reconcile the original request')
            self.receipts[(invitation.id,'membership')]=member
            if stop_after_membership:raise PartialAcceptance('membership committed; project access pending')
            self._pending(invitation,recipient)
            grant=ProjectAccessChange(operation_id=invitation.project_operation,
                expected_membership_revision=member.applied_membership_revision,
                expected_access_revision=invitation.approved_access_revision,
                expected_membership_generation=member.membership_generation,
                principal_id=invitation.recipient_id,role=invitation.role)
            access=self.core.change_access(project_approver,invitation.project,grant)
            self.receipts[(invitation.id,'project')]=access
            return member,access
