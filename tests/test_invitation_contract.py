"""Consumer-owned invitations must still exercise Core's actual ACL engine."""
from dataclasses import replace
from datetime import datetime,timedelta,timezone
import json
from uuid import uuid4

import pytest
from sqlalchemy import select,func

from contitext.auth import ProjectNotFoundError,TokenStore
from contitext.management_v1 import ManagementConflictError
from contitext.models import Principal,ProjectACL,WorkspaceMember,ManagementOperation
from contitext.repository import IdempotencyConflictError
from invitation_consumer_fixture import ConsumerFixture,Invitation,InvitationRejected,PartialAcceptance
from test_actors import actors
from test_management import identities,member_request


def invite(actors):
    ids,factory,repo,credential,core,human,other=identities(actors)
    recipient_id=uuid4()
    with factory.begin() as session:session.add(Principal(id=recipient_id,name='Verified recipient',actor_kind='human'))
    # This models the consumer's authenticated enrollment mapping before Core
    # workspace admission. Email/URL possession is never used as the identity.
    recipient=TokenStore.from_json(json.dumps({'recipient-test-session':{'principal_id':str(recipient_id),'name':'Verified recipient'}})).resolve('recipient-test-session')
    proposal=Invitation(id=uuid4(),recipient_id=recipient_id,workspace='team',project='team/project',role='reader',
        expires_at=datetime.now(timezone.utc)+timedelta(hours=1),membership_operation=uuid4(),project_operation=uuid4(),
        approved_membership_revision=core.members(human,'team').membership_revision,
        approved_access_revision=core.access(other,'team/project').access_revision,
        workspace_approver_id=ids['human'],project_approver_id=ids['other'])
    return ids,factory,core,ConsumerFixture(core),proposal,recipient,human,other


@pytest.mark.parametrize('invalid',['recipient','expired','cancelled','approver'])
def test_invalid_invitation_never_admits_or_grants(actors,invalid):
    ids,factory,core,consumer,proposal,recipient,human,other=invite(actors)
    if invalid=='recipient':recipient=human
    if invalid=='expired':proposal=replace(proposal,expires_at=datetime.now(timezone.utc)-timedelta(seconds=1))
    if invalid=='cancelled':consumer.cancel(proposal)
    if invalid=='approver':other=human
    with pytest.raises(InvitationRejected):consumer.accept(proposal,recipient,human,other)
    with factory() as session:
        assert session.get(WorkspaceMember,(ids['workspace'],proposal.recipient_id)) is None
        assert session.get(ProjectACL,(ids['project'],proposal.recipient_id)) is None
        assert session.scalar(select(func.count()).select_from(ManagementOperation))==0


def test_accepted_invitation_replays_exactly_and_cannot_widen_or_change_recipient(actors):
    ids,factory,core,consumer,proposal,recipient,human,other=invite(actors)
    result=consumer.accept(proposal,recipient,human,other)
    assert consumer.accept(proposal,recipient,human,other)==result
    with pytest.raises(IdempotencyConflictError):consumer.accept(replace(proposal,role='owner'),recipient,human,other)
    with pytest.raises(IdempotencyConflictError):consumer.accept(replace(proposal,recipient_id=human.principal_id),human,human,other)
    with factory() as session:
        assert session.get(ProjectACL,(ids['project'],recipient.principal_id)).role=='reader'
        assert session.get(ProjectACL,(ids['second'],recipient.principal_id)) is None
        assert session.scalar(select(func.count()).select_from(ManagementOperation))==2


@pytest.mark.parametrize('lost',[False,True])
def test_partial_admission_is_visible_and_exact_retry_completes_without_extra_grants(actors,lost):
    ids,factory,core,consumer,proposal,recipient,human,other=invite(actors)
    with pytest.raises(PartialAcceptance):consumer.accept(proposal,recipient,human,other,
        stop_after_membership=not lost,lose_membership_ack=lost)
    with factory() as session:
        assert session.get(WorkspaceMember,(ids['workspace'],recipient.principal_id)) is not None
        assert session.get(ProjectACL,(ids['project'],recipient.principal_id)) is None
    result=consumer.accept(proposal,recipient,human,other)
    assert result[1].applied_role=='reader'
    with factory() as session:assert session.scalar(select(func.count()).select_from(ManagementOperation))==2


def test_cancellation_after_admission_does_not_hide_committed_partial_state(actors):
    ids,factory,core,consumer,proposal,recipient,human,other=invite(actors)
    with pytest.raises(PartialAcceptance):consumer.accept(proposal,recipient,human,other,stop_after_membership=True)
    consumer.cancel(proposal)
    with pytest.raises(InvitationRejected):consumer.accept(proposal,recipient,human,other)
    assert (proposal.id,'membership') in consumer.receipts and (proposal.id,'project') not in consumer.receipts
    with factory() as session:
        assert session.get(WorkspaceMember,(ids['workspace'],recipient.principal_id)) is not None
        assert session.get(ProjectACL,(ids['project'],recipient.principal_id)) is None


def test_approver_revocation_is_checked_again_even_for_cached_admission(actors):
    ids,factory,core,consumer,proposal,recipient,human,other=invite(actors)
    with pytest.raises(PartialAcceptance):consumer.accept(proposal,recipient,human,other,stop_after_membership=True)
    with factory.begin() as session:session.get(WorkspaceMember,(ids['workspace'],ids['human'])).role='member'
    with pytest.raises(ProjectNotFoundError):consumer.accept(proposal,recipient,human,other)
    with factory() as session:assert session.get(ProjectACL,(ids['project'],recipient.principal_id)) is None


def test_removed_and_readmitted_recipient_cannot_reuse_old_acceptance(actors):
    ids,factory,core,consumer,proposal,recipient,human,other=invite(actors)
    with pytest.raises(PartialAcceptance):consumer.accept(proposal,recipient,human,other,stop_after_membership=True)
    core.change_member(human,'team',member_request(core.members(human,'team'),recipient.principal_id,None))
    core.change_member(human,'team',member_request(core.members(human,'team'),recipient.principal_id,'member'))
    with pytest.raises(ManagementConflictError):consumer.accept(proposal,recipient,human,other)
    with factory() as session:assert session.get(ProjectACL,(ids['project'],recipient.principal_id)) is None


def test_project_approval_change_after_admission_requires_fresh_review(actors):
    ids,factory,core,consumer,proposal,recipient,human,other=invite(actors)
    with pytest.raises(PartialAcceptance):consumer.accept(proposal,recipient,human,other,stop_after_membership=True)
    with factory.begin() as session:session.get(ProjectACL,(ids['project'],ids['reader'])).role='writer'
    with pytest.raises(ManagementConflictError):consumer.accept(proposal,recipient,human,other)
    with factory() as session:assert session.get(ProjectACL,(ids['project'],recipient.principal_id)) is None
