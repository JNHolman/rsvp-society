# RSVP Society

**An invite-only R&B event community with its own platform for membership, invitations and guest communication.**

I've spent more than 20 years DJing, and my experience promoting events shaped how I built RSVP Society. I wanted to know who I was inviting, who I could count on to show up and who was bringing a guest, without having to piece together the guest list from individual text messages.

I wanted RSVP Society to be more than a one-off party: a community that carries over from one event to the next. Knowing who actually came to the last event is just as important to me as knowing who responded to the invitation. As of December 2026, RSVP Society has approximately **2,500 members**.

RSVP Society gives the host one place to manage that process, from the first membership request to the last guest at the door. Members interact by text with Jade, RSVP Society's AI concierge, while the host manages the community, invitations and attendance through a web dashboard.

## The guest experience

1. **Request membership.** Someone requests to join, and the host reviews their request.
2. **Receive an invitation.** Selected members receive invitations in stages, starting with priority members.
3. **RSVP by text.** Members confirm, decline, ask questions or arrange to bring a guest by texting Jade, RSVP Society's AI concierge.
4. **Get event details.** Jade can share the location by text once the host's release rules allow it.
5. **Check in at the door.** The host records attendance for members and their guests.

Members remain part of the community between events. The host can use attendance history to prioritize future invitations and identify non-member guests who may be a good fit for the community.

## Meet Jade

Jade is the voice of RSVP Society. I designed her to sound like an event host: confident, direct and familiar with the event, rather than a customer-service chatbot.

Jade sends invitations and reminders and handles the questions and changes that come with them. For example:

- When someone accepts an invitation, the application checks eligibility and available RSVP space before confirming their place.
- When a member asks to bring a friend, the application checks the event's guest rules and reserves a place if permitted.
- One guest is allowed per invitation when the event permits it. Removing a guest before the cutoff releases the reservation; later requests go to the host for approval.
- When a guest asks for the address, Jade uses the event's venue-release settings to determine what information she can share.

Some questions have clear rules, so Jade doesn't need AI to answer them. Two examples from the [message handler](backend/lambda/sms_handler.py):

| Example guest text | Jade's programmed reply | What the application does |
| --- | --- | --- |
| Can I bring two guests? | One guest per invite. | Enforces the guest limit. |
| Can I book a table? | I'll have the person handling that get back to you. | Creates a request for the host. |

For more conversational questions, Jade uses [Claude](backend/lambda/jade_service.py). If an invited member asks whether a blazer fits the evening, Jade can use the event's saved dress code, style and the member's invitation status to answer naturally. [Her instructions](backend/lambda/jade_prompt.py) tell her to work with the event details she's given and ask for help when an essential answer is missing. The app turns that handoff into a request for the host.

Before the location is available to a member, the app leaves the saved venue and address fields out of the information sent to Claude.

The host can also ask Jade to [draft an invitation and two reminders](backend/lambda/admin_event_routes.py), then review and edit the messages in the dashboard. The host decides when to send them. Membership decisions stay with the host, and the application handles guest-list changes and event rules rather than leaving them to Claude.

## Running an event

The dashboard lets the host manage membership requests, member tiers, event settings, invitation audiences, confirmations and attendance.

| Feature | Why it matters |
| --- | --- |
| Approved membership | Build an ongoing community instead of collecting a separate list for each event. |
| Invitation waves | Prioritize members using attendance history and host-set tiers, then expand to other eligible members. The host can preview the audience, exclude individual members and control automated waves. |
| Attendance forecasting | The host sets an expected attendance rate. The application uses that rate and venue capacity to calculate a [confirmation target](backend/lambda/capacity_policy.py) that accounts for expected no-shows. This RSVP target can exceed venue capacity; it is not a physical occupancy limit. |
| Guest management | Track +1s, guest changes, cancellations and cutoffs alongside member confirmations. |
| Venue release | Choose when eligible guests can receive the location: at invitation, at confirmation or starting 48 hours before the event for confirmed guests ([venue policy](backend/lambda/event_policy.py)). |
| Door check-in | Record who actually attended, distinguish members from non-member guests and use attendance history for future invitations. |

I designed the platform around one active event at a time, with past event records available when planning the next one.

## Engineering decisions and tradeoffs

The difficult part is keeping the guest list accurate when several things happen at once. A member may confirm, cancel or change a +1 just as another invitation wave is being prepared.

- **Serverless over always-on servers:** Event activity comes in bursts, so I chose AWS Lambda rather than running servers continuously. The tradeoff is limited execution time. The [invitation sender](backend/lambda/invite_sender.py) handles at most four recipients per invocation and continues the rest under the same job, leaving time for messaging-provider retries.
- **DynamoDB over a relational database:** On-demand capacity suits the event workload, but without relational constraints the application must enforce consistency across member, invitation and event records. Conditional writes, transactions and revision-aware reconciliation protect [capacity and RSVP changes](backend/lambda/invite_capacity.py) from conflicting or stale updates. [Check-in and attendance updates](backend/lambda/attendance_store.py) are transactional.
- **Invitation reliability:** The [invitation handler](backend/lambda/invite_handler.py) excludes members already reserved as guests from later waves. The sender revalidates eligibility at send time; job claims prevent competing waves from processing the same job, while receipt records reduce duplicate processing on retries.
- **AI conversation, application-controlled decisions:** Giving Jade more flexibility makes text interactions feel natural, but a model should not decide who gets in or change reservations. I kept the guest-list rules in code and use Claude for conversation, drafting and handoffs. That requires maintaining both paths, but keeps the application in charge of guest records.
- **Attendance-based prioritization:** Real attendance is more useful than RSVP counts alone, but new members have little history and past attendance does not guarantee future turnout. [Invitation tiers](backend/lambda/invite_logic.py) account for short histories and let the host override priority.

## Architecture

The website and Jade share an AWS backend for membership, invitations, guest management and event operations.

```mermaid
flowchart TD
    Site["Website and host dashboard<br/>Netlify frontend package"]
    QuoIn["Quo SMS (inbound)"]
    QuoOut["Quo SMS (outbound)"]
    Claude["Anthropic Claude"]

    Site -->|HTTPS| Edge
    QuoIn -->|Signed webhooks| Edge

    subgraph AWS["AWS"]
        Edge["CloudFront"]
        API["API Gateway + regional WAF"]
        Lambda["Python Lambda<br/>Event and guest management"]
        Data[("DynamoDB")]
        Schedule["EventBridge Scheduler"]
        Monitor["CloudWatch"]
        Alerts["SNS"]

        Edge --> API --> Lambda
        Schedule -->|Scheduled work| Lambda
        Lambda <-->|Read and write| Data
        Lambda -.->|Logs and metrics| Monitor
        Monitor -->|Alarm notifications| Alerts
    end

    Lambda <-->|Conversation context| Claude
    Lambda -->|Send messages| QuoOut
```

The website and Quo webhooks use the same API. Outbound texts are sent directly through Quo's API. Photos are served separately through CloudFront and S3. Secrets Manager supplies credentials.

| Component | Responsibility |
| --- | --- |
| HTML, CSS and JavaScript (Netlify package) | Public membership request page and host dashboard. |
| CloudFront, AWS WAF and API Gateway | [CloudFront](backend/terraform/cloudfront_api.tf) forwards HTTPS requests to the regional API Gateway protected by AWS WAF; API caching is disabled. |
| Python / AWS Lambda | Membership, invitations, SMS conversations, events and check-in. |
| DynamoDB | Member profiles, events, invitations, confirmations, guests and attendance history. On-demand capacity supports variable activity. |
| EventBridge Scheduler | Scheduled invitation waves, reminders and follow-ups. |
| Quo / Anthropic Claude | Quo delivers text messages; Claude provides conversational responses. |
| S3 and a separate CloudFront distribution | [Photo storage and cached delivery](backend/terraform/storage.tf), with direct public S3 access blocked. |
| Terraform and GitHub Actions | Infrastructure configuration, testing and packaging. |
| CloudWatch and SNS | Operational dashboards, metrics and alerts. |

## Security and operations

The platform holds member contact details, attendance history and event locations. I designed security around who can access that information, who can change guest records and how the system handles untrusted requests.

| Security decision | Why I chose it and what it costs |
| --- | --- |
| Host access | A [shared administrative token](backend/lambda/admin_handler.py), checked on protected routes, keeps access simple for a host-managed platform. It does not provide individual staff identities or per-user permissions. |
| Limit access within AWS | [Function-specific IAM roles](backend/terraform/iam_per_function.tf) restrict which tables and secrets each Lambda can use. Secrets Manager keeps credentials out of the application source. Separate policies require more maintenance but reduce the impact of a compromised function. |
| Protect the API | [CloudFront](backend/terraform/cloudfront_api.tf) and [AWS WAF](backend/terraform/main.tf) use an origin-verification header and rate limits on sensitive routes to reduce direct API bypass and request abuse. These controls complement rather than replace application authentication. |
| Verify incoming texts | [Timestamped HMAC signatures](backend/lambda/sms_webhook.py) verify message authenticity and limit replay exposure. [Inbound receipts](backend/lambda/sms_handler.py) suppress duplicate processing of identified messages and allow retries after failures; opt-outs remain independent of receipt storage. |
| Protect guest privacy | Venue-release rules withhold saved location fields from the context sent to Claude until the member is eligible. The application, not the model, controls membership and reservations. Photos use encrypted S3 storage with public bucket access blocked; CloudFront provides delivery, rather than making the bucket public. |
| Preserve records and accountability | DynamoDB point-in-time recovery helps recover key records. The [audit trail](backend/lambda/audit_log.py) records administrative actions with a token fingerprint and a one-year expiration policy. Audit writes are best-effort so a logging outage does not block event operations, but that means the trail is not guaranteed to be complete. |

[CloudWatch dashboards and alerts](backend/terraform/cloudwatch_dashboard.tf) track API and Lambda errors, throttling, latency, rejected webhook signatures and scheduled workflow failures. A [read-only reconciliation workflow](.github/workflows/reconcile-production.yml) checks production records for inconsistencies without changing them. Public workflow logs and reports contain aggregate counts only; local operators can request sensitive record-level diagnostics with `--details`. Superseded photo versions and Lambda logs have 30-day retention settings. Opting out stops future invitations and reminders while preserving attendance history.

## Testing and delivery

The [December 22 regression run](https://github.com/JNHolman/rsvp-society/actions/runs/51086371131) passed **349 Python tests and 23 JavaScript tests**, along with application packaging, Python dependency auditing and Terraform validation.

The integration tests use simulated AWS services to exercise guest changes, duplicate check-ins, invitation eligibility, capacity reservations, opt-outs and venue-release rules. The [deployment workflow](.github/workflows/deploy.yml) runs these checks automatically; production infrastructure changes require a manual workflow run from `main`.

