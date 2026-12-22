# RSVP Society

**A private event platform for managing membership, invitations and guest communication.**

After years of promoting events, I wanted a better way to manage invitations, guest lists and attendance. Putting together a good event is about bringing the right people together, knowing who is coming and keeping things organized when plans change.

RSVP Society gives the host one place to manage that process, from the first membership request to the last guest at the door. Members interact by text, while the host manages the community, invitations and attendance through a web dashboard.

## The guest experience

1. **Request membership.** A prospective member submits an access request for the host to review.
2. **Receive an invitation.** Approved members receive invitations in waves based on their eligibility and priority.
3. **RSVP by text.** Members confirm, decline, ask questions or arrange a +1 with Jade, the Society's text host.
4. **Get event details.** Confirmed guests receive private venue information when the host's event policy permits it.
5. **Check in at the door.** The host records attendance for members and their guests.

Members remain part of the community between events. The host can use attendance history to prioritize future invitations and identify non-member guests who may be a good fit for the community.

## Meet Jade

Jade is the personality behind RSVP Society's text messages. I designed her to sound like an event host: confident, direct and familiar with the event, rather than a customer-service chatbot.

She handles invitations, replies, guest changes, reminders and common questions. A conversation might involve a member confirming attendance, asking to bring a friend and later changing that arrangement.

Jade can understand a request and respond using the event and member context, but the application decides what is allowed. It checks invitation eligibility, consent, capacity, guest rules and deadlines before updating the guest list. If a request requires an exception or a judgment call, it goes to the host.

That separation lets Jade communicate naturally without giving the language model authority over membership, attendance or private information. Jade should only confirm a change after the application saves it.

## Running an event

Through the host dashboard, the host manages membership requests, member tiers, event settings, invitation audiences, confirmations and attendance.

| Feature | Why it matters |
| --- | --- |
| Approved membership | Build an ongoing community instead of collecting a separate list for each event. |
| Invitation waves | Give priority members the first opportunity to respond, then expand to other eligible members. Preview audiences, recheck eligibility and control automated waves. |
| Attendance forecasting | Use the configured expected show rate and event capacity to set a [confirmation target](backend/lambda/capacity_policy.py). Confirmations may exceed physical capacity when the forecast anticipates no-shows. |
| Guest management | Track +1s, guest changes, cancellations and cutoffs alongside member confirmations. |
| Venue release | Withhold the location from initial invitations and reveal it according to the [event's rules](backend/lambda/event_policy.py). |
| Door check-in | Record who actually attended, distinguish members from non-member guests and use attendance history for future invitations. |

The platform manages one active event at a time and retains historical event records. That fits the way I run events without adding the complexity of a general-purpose event marketplace.

## Engineering decisions

The difficult part is keeping the guest list accurate when several things happen at once. A member may confirm, cancel or change a +1 just as another invitation wave is being prepared.

- **Consistent guest counts:** DynamoDB conditional writes, transactions and revision-aware reconciliation protect [capacity and RSVP changes](backend/lambda/invite_capacity.py) from conflicting or stale updates.
- **Reliable invitations:** [Eligibility rules](backend/lambda/invite_logic.py) exclude members already reserved as guests. Audiences are revalidated at send time, and job claims protect against competing manual and scheduled waves.
- **Safe retries:** Receipt and claim records reduce duplicate processing when SMS webhooks, scheduled jobs or Lambda invocations retry. [Check-in and related attendance updates](backend/lambda/attendance_store.py) are transactional.
- **AI with defined authority:** [Jade's service](backend/lambda/jade_service.py) supplies contextual responses, while application services enforce event rules and route exceptions to the host.

## Architecture

I chose serverless AWS services because event activity is concentrated around invitations, RSVP deadlines and event day rather than requiring servers to run continuously.

| Component | Responsibility |
| --- | --- |
| HTML, CSS and JavaScript (Netlify package) | Public membership request page and host dashboard. |
| CloudFront, AWS WAF and API Gateway | HTTPS API entry point, request filtering and routing; API caching is disabled. |
| Python / AWS Lambda | Membership, invitations, SMS conversations, events and check-in. |
| DynamoDB | Member profiles, events, invitations, confirmations, guests and attendance history. On-demand capacity supports variable activity. |
| EventBridge Scheduler | Scheduled invitation waves, reminders and follow-ups. |
| SMS provider / language model | Text delivery and conversational responses; application code remains authoritative. |
| S3 and a separate CloudFront distribution | Photo storage and cached delivery through an origin protected from direct public S3 access. |
| Terraform and GitHub Actions | Infrastructure configuration, testing and packaging. |
| CloudWatch and SNS | Operational dashboards, metrics and alerts. |

## Security and operations

- Authenticated administrative routes and function-specific IAM roles limit access to backend operations.
- Timestamped HMAC verification protects inbound SMS webhooks. Consent and opt-out checks govern outbound messages.
- Secrets Manager stores credentials. Event policies control when Jade can disclose venue information.
- DynamoDB point-in-time recovery and retention settings protect important records, including the audit trail.
- [CloudWatch dashboards and alerts](backend/terraform/cloudwatch_dashboard.tf) cover API and Lambda errors, throttling, latency and scheduled workflow failures.
- A [read-only reconciliation workflow](.github/workflows/reconcile-production.yml) checks production records for inconsistencies without changing them.

Storage lifecycle policies and bounded log retention limit unnecessary persistence. Deterministic processing handles routine state changes and duplicate suppression without requiring a language model for every operation.

## Testing and delivery

The [CI run](https://github.com/JNHolman/rsvp-society/actions/runs/48319327346) passed 349 Python tests and 23 JavaScript tests, plus application packaging, dependency auditing and Terraform validation.

Tests cover conflicting guest changes, duplicate check-ins, invitation eligibility, capacity reservations, opt-outs and venue privacy. The CI integration tests use simulated AWS services. Production infrastructure deployment requires an explicit action in the [deployment workflow](.github/workflows/deploy.yml).

