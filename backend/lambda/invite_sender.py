import json
import os
import time

import boto3
from botocore.exceptions import ClientError
from boto3.dynamodb.types import TypeSerializer
from admin_shared import coerce_bool
from capacity_policy import expected_show_rate
from invite_logic import wave_capacity_inputs


def reserve_invite(invites, members, item: dict, expected_status: str | None = None) -> None:
    """Atomically reserve only while the member and event remain eligible."""
    av = TypeSerializer().serialize
    member = members.get_item(Key={"phone": item["phone"]}, ConsistentRead=True).get("Item") or {}
    if member.get("status") != "APPROVED" or coerce_bool(member.get("optOut", False)) or (member.get("smsOptIn") is not None and not coerce_bool(member["smsOptIn"])):
        raise ValueError("Member is no longer eligible for SMS")
    member_condition = "#s = :approved"
    member_values = {":approved": av("APPROVED")}
    for field in ("optOut", "smsOptIn"):
        if field in member:
            member_condition += f" AND {field} = :{field}"
            member_values[f":{field}"] = av(member[field])
        else:
            member_condition += f" AND attribute_not_exists({field})"
    put = {"TableName": invites.name, "Item": {k: av(v) for k, v in item.items()},
           "ConditionExpression": "attribute_not_exists(phone)"}
    if expected_status is not None:
        put.update(ConditionExpression="#s = :expected",
                   ExpressionAttributeNames={"#s": "status"},
                   ExpressionAttributeValues={":expected": av(expected_status)})
    try:
        boto3.client("dynamodb").transact_write_items(TransactItems=[
            {"Put": put},
            {"ConditionCheck": {
                "TableName": members.name, "Key": {"phone": av(item["phone"])},
                "ConditionExpression": member_condition,
                "ExpressionAttributeNames": {"#s": "status"},
                "ExpressionAttributeValues": member_values,
            }},
            {"ConditionCheck": {
                "TableName": os.getenv("EVENTS_TABLE_NAME", "rsvp-events"),
                "Key": {"eventId": av(item["eventId"])},
                "ConditionExpression": "event_status = :live AND (attribute_not_exists(archived) OR archived = :false) AND (attribute_not_exists(hardDeleting) OR hardDeleting = :false)",
                "ExpressionAttributeValues": {":live": av("LIVE"), ":false": av(False)},
            }},
        ])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException":
            reasons = exc.response.get("CancellationReasons") or []
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed" and all(r.get("Code") in (None, "None") for r in reasons[1:]):
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "Invite already exists or changed"}}, "PutItem") from exc
        raise


def _get_members_for_locked_phones(phones: list[str], members_t, *, calc_tier, logger) -> list[dict]:
    """Batch-read only a locked-send continuation's remaining recipients."""
    client = members_t.meta.client
    table_name = members_t.name
    found = {}
    for start in range(0, len(phones), 100):
        pending = {table_name: {"Keys": [{"phone": phone} for phone in phones[start:start + 100]]}}
        for _attempt in range(4):
            if not pending:
                break
            try:
                response = client.batch_get_item(RequestItems=pending)
                for member in response.get("Responses", {}).get(table_name, []):
                    found[member.get("phone")] = member
                pending = response.get("UnprocessedKeys") or {}
            except Exception:
                logger.exception("invite continuation: selected-member batch read failed")
                raise
        if pending:
            raise RuntimeError("invite continuation: selected-member batch read left unprocessed keys")

    eligible = []
    for phone in phones:
        member = found.get(phone)
        if not member or (member.get("status") or "").upper() != "APPROVED":
            continue
        if coerce_bool(member.get("optOut", False)):
            continue
        if member.get("smsOptIn") is not None and not coerce_bool(member.get("smsOptIn")):
            continue
        member["_tier"] = calc_tier(member)
        eligible.append(member)
    return eligible


def _select_recipients(body, event_id, current_event, capacity, wave_number, wave_size, deps):
    _apply_audience_filters = deps['_apply_audience_filters']
    _event_promotion_geography = deps['_event_promotion_geography']
    _build_invite_list = deps['_build_invite_list']
    _get_analytics = deps['_get_analytics']
    _get_approved_members = deps['_get_approved_members']
    _get_existing_invited_phones = deps['_get_existing_invited_phones']
    _resolve_wave_capacity = deps['_resolve_wave_capacity']
    members_table = deps['members_table']
    normalize_phone = deps['normalize_phone']
    logger = deps['logger']
    calc_tier = deps['calc_tier']
    raw_phones = body.get("phones") or []
    selected_phones = []
    for p in raw_phones:
        if p:
            try:
                selected_phones.append(normalize_phone(p))
            except ValueError:
                logger.warning("handle_send: skipping malformed phone in selected list (length=%d)", len(str(p)))

    try:
        female_pct   = int(body.get("femalePercent") or 60)
    except (ValueError, TypeError):
        raise ValueError("femalePercent must be an integer")

    if not (0 <= female_pct <= 100):
        raise ValueError("femalePercent must be 0–100")
    if not event_id or capacity < 1:
        raise ValueError("eventId and capacity required")

    is_server_continuation = bool(body.get("_serverContinuation"))
    # Resolve a wave once. Continuations only read the locked remainder.
    existing_invites = set() if is_server_continuation else _get_existing_invited_phones(event_id)

    if wave_number >= 2 and not wave_size:
        analytics = _get_analytics(event_id)
        inputs = wave_capacity_inputs(analytics, len(existing_invites), expected_show_rate(current_event))
        effective_capacity = _resolve_wave_capacity(capacity, wave_number, wave_size, **inputs)
    else:
        effective_capacity = _resolve_wave_capacity(capacity, wave_number, wave_size)

    if is_server_continuation and selected_phones:
        selected_members = _get_members_for_locked_phones(
            selected_phones, members_table(), calc_tier=calc_tier, logger=logger
        )
        return selected_members, effective_capacity

    approved_members = _get_approved_members()
    available_members = [m for m in approved_members if m.get("phone") not in existing_invites]
    if selected_phones:
        # Keep preview order while rechecking approval, consent and existing invites.
        full_member_map = {}
        for member in available_members:
            raw_phone = member.get("phone")
            if not raw_phone:
                continue
            try:
                full_member_map[normalize_phone(raw_phone)] = member
            except ValueError:
                continue
        selected_members = [full_member_map[p] for p in selected_phones if p in full_member_map]
    else:
        if not _event_promotion_geography(current_event):
            raise ValueError("Event ZIP code and promotion radius are required before building an invite audience")
        members_list = _apply_audience_filters(available_members, body.get("audienceFilters") or {}, current_event)
        result = _build_invite_list(members_list, effective_capacity, female_pct, body.get("removedPhones") or [], wave_number)
        selected_members = result["members"]
    return selected_members, effective_capacity


def _invite_chunk(selected_members, normalize_phone):
    # Three provider attempts per recipient must fit the Lambda timeout.
    try:
        max_per_invocation = min(4, max(1, int(os.getenv("INVITE_MAX_PER_INVOCATION", "4"))))
    except (TypeError, ValueError):
        max_per_invocation = 4
    remainder_members = selected_members[max_per_invocation:]
    selected_members = selected_members[:max_per_invocation]
    remainder_phones = []
    for member in remainder_members:
        raw_phone = member.get("phone")
        if not raw_phone:
            continue
        try:
            remainder_phones.append(normalize_phone(raw_phone))
        except ValueError:
            continue
    return selected_members, remainder_phones


def _reserve_recipient(invites_t, members_t, new_invite_item, retryable, logger):
    phone = new_invite_item["phone"]
    event_id = new_invite_item["eventId"]
    try:
        reserve_invite(invites_t, members_t, new_invite_item)
    except ClientError as ce:
        if ce.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        # Row exists — check if it's a retryable status or a real invite
        try:
            existing = invites_t.get_item(
                Key={"eventId": event_id, "phone": phone},
                ProjectionExpression="#s",
                ExpressionAttributeNames={"#s": "status"},
            ).get("Item", {})
            existing_status = (existing.get("status") or "").upper()
        except Exception:
            existing_status = "INVITED"  # assume real invite if lookup fails
        if existing_status not in retryable:
            return False
        reserve_invite(invites_t, members_t, new_invite_item, existing_status)
        logger.info(
            "invite: overwrote %s row with fresh INVITED phone=...%s",
            existing_status, phone[-4:],
        )
    return True


def _send_invitation(phone, message, send_sms, logger):
    for attempt in range(3):
        try:
            msg_id = send_sms(phone, message)
            return True, msg_id
        except RuntimeError as sms_err:
            err_str = str(sms_err)
            if "429" in err_str or "rate" in err_str.lower():
                wait = (attempt + 1) * 1.5
                logger.warning(
                    "invite send rate limited, waiting %.1fs phone=...%s attempt=%d",
                    wait, phone[-4:], attempt + 1,
                )
                time.sleep(wait)
                continue
            logger.exception(
                "invite send non-retryable error phone=...%s — will mark FAILED",
                phone[-4:],
            )
            break
    return False, None


def _deliver_chunk(selected_members, current_event, event_id, wave_number, job_id, message_override, deps):
    _build_sms_message = deps['_build_sms_message']
    _invite_message_metadata = deps['_invite_message_metadata']
    _invites_table = deps['_invites_table']
    _now_iso = deps['_now_iso']
    members_table = deps['members_table']
    normalize_phone = deps['normalize_phone']
    send_sms = deps['send_sms']
    logger = deps['logger']
    invites_t = _invites_table()
    members_t = members_table()
    now = _now_iso()

    sms_enabled = (os.getenv("SMS_ENABLED", "false") or "").lower() == "true"
    message_meta = _invite_message_metadata(current_event, message_override)
    sent            = 0
    failed          = 0
    invites_written = 0
    already_invited = 0

    for m in selected_members:
        phone = normalize_phone(m.get("phone", ""))
        if not phone:
            continue

        try:
            new_invite_item = {
                "eventId":    event_id,
                "phone":      phone,
                "status":     "INVITED",
                "gender":     m.get("gender", ""),
                "tier":       m["_tier"],
                "invitedAt":  now,
                "waveNumber": wave_number,
                "waveSentAt": now,
                "name":       m.get("name", ""),
                "lastName":   m.get("lastName", ""),
                "eventSlug":  event_id,
                "eventLabel": current_event.get("event_label") or current_event.get("label") or event_id,
                "jobId":      job_id,
                "smsSendStatus": "PENDING",
                **message_meta,
            }
            if not _reserve_recipient(invites_t, members_t, new_invite_item, deps["_RETRYABLE_STATUSES_IMPORTED"], logger):
                already_invited += 1
                continue
            invites_written += 1
            if sms_enabled:
                message = _build_sms_message(m, current_event, message_override)
                sms_succeeded, msg_id = _send_invitation(phone, message, send_sms, logger)
                if sms_succeeded:
                    sent += 1
                else:
                    failed += 1
                    logger.error("invite send failed phone=...%s — marking FAILED", phone[-4:])
                    try:
                        invites_t.update_item(
                            Key={"eventId": event_id, "phone": phone},
                            UpdateExpression="SET #s = :failed, smsSendStatus = :failed",
                            ExpressionAttributeNames={"#s": "status"},
                            ExpressionAttributeValues={":failed": "FAILED", ":job": job_id, ":invited": "INVITED"},
                            ConditionExpression="attribute_exists(phone) AND jobId = :job AND #s = :invited",
                        )
                    except Exception:
                        logger.exception("invite: failed to mark FAILED status phone=...%s", phone[-4:])
                if msg_id:
                    try:
                        invites_t.update_item(
                            Key={"eventId": event_id, "phone": phone},
                            UpdateExpression="SET quoMessageId = :mid, messageProvider = :provider, messageTrackedAt = :now, smsSendStatus = :sent",
                            ExpressionAttributeValues={":mid": msg_id, ":provider": "quo", ":now": _now_iso(), ":sent": "SENT", ":job": job_id, ":deleted": "DELETED"},
                            ExpressionAttributeNames={"#s": "status"},
                            ConditionExpression="attribute_exists(phone) AND jobId = :job AND #s <> :deleted",
                        )
                    except Exception:
                        logger.exception("invite send: failed to store msg_id phone=...%s", phone[-4:])
                time.sleep(0.25)
                if not sms_succeeded:
                    continue

            # Bookkeeping failure must never reopen an accepted invitation.
            try:
                members_t.update_item(
                    Key={"phone": phone},
                    UpdateExpression="SET invitedCount = if_not_exists(invitedCount, :zero) + :one, lastSeenAt = :now",
                    ExpressionAttributeValues={":zero": 0, ":one": 1, ":now": now, ":approved": "APPROVED"},
                    ExpressionAttributeNames={"#s": "status"},
                    ConditionExpression="attribute_exists(phone) AND #s = :approved",
                )
            except Exception:
                logger.exception(
                    "invite send: SMS succeeded but invitedCount update failed phone=...%s",
                    phone[-4:],
                )

        except Exception:
            failed += 1
            logger.exception("invite send failed event=%s phone=...%s", event_id, phone[-4:])
            try:
                invites_t.delete_item(
                    Key={"eventId": event_id, "phone": phone},
                    ConditionExpression="jobId = :job AND #s = :invited AND smsSendStatus = :pending",
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={":job": job_id, ":invited": "INVITED", ":pending": "PENDING"},
                )
            except Exception:
                logger.exception("invite send: failed to clean up invite row phone=...%s", phone[-4:])
            continue
    return {
        "queued": len(selected_members), "invitesWritten": invites_written,
        "smsSent": sent, "failed": failed, "alreadyInvited": already_invited,
    }


def _schedule_followups(current_event, event_id, body, wave_number, completion, deps):
    if wave_number not in (1, 2, 3) or completion["smsSent"] <= 0:
        return
    logger = deps["logger"]
    schedule_auto_wave = deps.get("_schedule_auto_wave")
    if callable(schedule_auto_wave) and wave_number in (1, 2) and not deps["coerce_bool"](body.get("manualSend", False)):
        try:
            schedule_result = schedule_auto_wave(
                current_event,
                wave_number,
                female_percent=int(body.get("femalePercent") or 60),
                audience_filters=body.get("audienceFilters") or {},
            )
            completion.update({
                "autoWaveStatus": "SCHEDULED" if schedule_result.get("scheduled") else "SKIPPED",
                "autoWaveNumber": wave_number + 1,
                "autoWaveAt": schedule_result.get("responseWindowHours"),
                "autoWaveReason": schedule_result.get("reason", ""),
            })
        except Exception as exc:
            logger.exception("auto_wave_failed stage=schedule event=%s wave=%d", event_id, wave_number)
            completion.update({"autoWaveStatus": "FAILED", "autoWaveError": str(exc)[:300]})

    from followups import schedule
    try:
        completion["responseFollowupScheduled"] = schedule(current_event, 'wave', wave_number, after_hours=72)
    except Exception as exc:
        logger.exception("response follow-up could not be scheduled")
        completion["responseFollowupError"] = str(exc)[:200]


def execute_send(body: dict, origin: str, token: str, job_id: str, *, deps: dict):
    ACTION_INVITE_SENT = deps['ACTION_INVITE_SENT']
    MANUAL_WAVE_NUMBER = deps['MANUAL_WAVE_NUMBER']
    _assert_formal_wave_available = deps['_assert_formal_wave_available']
    _execute_confirmed_update = deps['_execute_confirmed_update']
    _get_next_wave_number = deps['_get_next_wave_number']
    _now_iso = deps['_now_iso']
    _resolve_active_invitable_event = deps['_resolve_active_invitable_event']
    _update_job = deps['_update_job']
    _validate_initial_invite_text = deps['_validate_initial_invite_text']
    coerce_bool = deps['coerce_bool']
    log_action = deps['log_action']
    normalize_phone = deps['normalize_phone']
    logger = deps['logger']
    event_id   = (body.get("eventId") or "").strip()

    # Guard: active event must match submitted eventId before sending
    try:
        current_event = _resolve_active_invitable_event(event_id)
    except ValueError:
        raise
    except Exception:
        logger.exception("invite: failed to check event state before blast event=%s", event_id)
        raise ValueError("Could not verify event state — blast aborted")

    if coerce_bool(body.get("confirmedUpdate", False)):
        _execute_confirmed_update(body, current_event, token, job_id)
        return

    capacity   = int(body.get("capacity") or 0)
    wave_number = int(body.get("waveNumber") or 0)
    if wave_number < 1:
        wave_number = MANUAL_WAVE_NUMBER if coerce_bool(body.get("manualSend", False)) else _get_next_wave_number(event_id)
    if wave_number > 0:
        _assert_formal_wave_available(wave_number)
    wave_size = int(body.get("waveSize") or 0)
    message_override = (body.get("messageOverride") or "").strip()
    _validate_initial_invite_text(message_override or (current_event.get("invite_template") or ""), current_event)
    selected_members, effective_capacity = _select_recipients(
        body, event_id, current_event, capacity, wave_number, wave_size, deps
    )
    chunk, remainder_phones = _invite_chunk(selected_members, normalize_phone)
    progress = body.get("_continuationProgress") or {}
    counts = _deliver_chunk(chunk, current_event, event_id, wave_number, job_id, message_override, deps)
    cumulative = {key: int(progress.get(key) or 0) + count for key, count in counts.items()}
    if remainder_phones:
        continuation_body = dict(body)
        continuation_body["phones"] = remainder_phones
        continuation_body["autoWave"] = False
        continuation_body["lockedWave"] = True
        continuation_body["_continuationProgress"] = cumulative
        continuation_body["_serverContinuation"] = True
        continuation_body["waveSize"] = effective_capacity
        _update_job(job_id, {
            "status": "PROCESSING",
            "invitesWritten": cumulative["invitesWritten"],
            "smsSent": cumulative["smsSent"],
            "failed": cumulative["failed"],
            "eventId": event_id,
            "waveNumber": wave_number,
            "breakdown": json.dumps(cumulative),
            "message": f"Continuing invite send: {len(remainder_phones)} recipients remaining",
        })
        try:
            fn_name = os.getenv("AWS_LAMBDA_FUNCTION_NAME", "rsvp-invite-handler")
            boto3.client("lambda").invoke(
                FunctionName=fn_name,
                InvocationType="Event",
                Payload=json.dumps({
                    "asyncBlast": True,
                    "continuation": True,
                    "jobId": job_id,
                    "token": token,
                    "blastBody": continuation_body,
                }).encode(),
            )
        except Exception as exc:
            logger.exception("invite continuation invoke failed job_id=%s", job_id)
            _update_job(job_id, {
                "status": "FAILED",
                "completedAt": _now_iso(),
                "error": f"continuation invoke failed: {str(exc)[:300]}",
            })
            raise
        return

    # Final chunk: write cumulative blast stats to the exact event record used for analytics.
    try:
        events_t = boto3.resource("dynamodb").Table(os.getenv("EVENTS_TABLE_NAME", "rsvp-events"))
        stat_values = {
            ":now": _now_iso(),
            ":sent": cumulative["smsSent"],
            ":failed": cumulative["failed"],
            ":wave": wave_number,
            ":zero": 0,
        }
        stat_expr = (
            "SET lastBlastAt = :now, "
            "lastBlastSmsSent = :sent, "
            "lastBlastFailed = :failed, "
            "lastBlastWave = :wave, "
            "lastBlastDeliveredCount = :zero"
        )
        events_t.update_item(Key={"eventId": event_id}, UpdateExpression=stat_expr, ExpressionAttributeValues=stat_values, ConditionExpression="attribute_exists(eventId) AND attribute_not_exists(hardDeleting)")
    except Exception:
        logger.exception("invite send: failed to write blast stats to event record")

    log_action(
        token=token,
        action=ACTION_INVITE_SENT,
        metadata={
            "eventId":        event_id,
            "waveNumber":     wave_number,
            "waveSize":       effective_capacity,
            "invitesWritten": cumulative["invitesWritten"],
            "smsSent":        cumulative["smsSent"],
            "failed":         cumulative["failed"],
            "lockedWave":     coerce_bool(body.get("lockedWave", False)),
            "manualOverride": bool(message_override),
        },
    )

    completion = {
        "status":         "COMPLETE",
        "completedAt":    _now_iso(),
        "invitesWritten": cumulative["invitesWritten"],
        "smsSent":        cumulative["smsSent"],
        "failed":         cumulative["failed"],
        "eventId":        event_id,
        "waveNumber":     wave_number,
        "breakdown": json.dumps(cumulative),
        "message": "Invite send complete",
    }

    _schedule_followups(current_event, event_id, body, wave_number, completion, deps)
    _update_job(job_id, completion)
