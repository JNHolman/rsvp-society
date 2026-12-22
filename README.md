# RSVP Society

**A private event platform for managing membership, invitations and guest communication.**

I've spent more than 20 years DJing, and my experience promoting events shaped how I built RSVP Society. I wanted to know who I was inviting, who I could count on to show up and who was bringing a guest, without having to piece together the guest list from individual text messages.

I also wanted to build a community that carries over from one event to the next. Knowing who actually came to the last event is just as important to me as knowing who responded to the invitation.

RSVP Society gives the host one place to manage that process, from the first membership request to the last guest at the door. Members interact by text, while the host manages the community, invitations and attendance through a web dashboard.

## The guest experience

1. **Request membership.** Someone requests to join, and the host reviews their request.
2. **Receive an invitation.** Selected members receive invitations in stages, starting with priority members.
3. **RSVP by text.** Members confirm, decline, ask questions or arrange to bring a guest by texting Jade, the Society's AI concierge.
4. **Get event details.** Guests receive the location by text at the time set by the host.
5. **Check in at the door.** The host records attendance for members and their guests.

Members remain part of the community between events. The host can use attendance history to prioritize future invitations and identify non-member guests who may be a good fit for the community.

## Meet Jade

Jade is the personality behind RSVP Society's text messages. I designed her to sound like an event host: confident, direct and familiar with the event, rather than a customer-service chatbot.

Jade sends invitations and reminders and handles the questions and changes that come with them. For example:

- When someone accepts an invitation, the application checks eligibility and available RSVP space before confirming their place.
- When a member asks to bring a friend, the application checks the event's guest rules and reserves a place if permitted.
- If a member removes their guest, the reservation is released. One guest is allowed per invitation when the event permits it.
- When a guest asks for the address, Jade uses the event's venue-release settings to determine what information she can share.

Two examples from the [message handler](backend/lambda/sms_handler.py):

| Example guest text | Jade's programmed reply | What the application does |
| --- | --- | --- |
| Can I bring two guests? | One guest per invite. | Enforces the guest limit. |
| Can I book a table? | I'll have the person handling that get back to you. | Creates a request for the host. |

I wanted Jade to feel like part of the event. I use [Claude](backend/lambda/jade_service.py) for conversational responses, but membership, reservations and event rules stay under the application's or the host's control.

## Running an event

The dashboard lets the host manage membership requests, member tiers, event settings, invitation audiences, confirmations and attendance.

| Feature | Why it matters |
| --- | --- |
| Approved membership | Build an ongoing community instead of collecting a separate list for each event. |
| Invitation waves | Give priority members the first opportunity to respond, then expand to other eligible members. Preview audiences, recheck eligibility and control automated waves. |
| Attendance forecasting | The host sets an expected attendance rate. The application uses that rate and venue capacity to calculate a [confirmation target](backend/lambda/capacity_policy.py) that accounts for expected no-shows. This RSVP target can exceed venue capacity; it is not a physical occupancy limit. |
| Guest management | Track +1s, guest changes, cancellations and cutoffs alongside member confirmations. |
| Venue release | Choose when guests receive the location: at invitation, at confirmation or starting 48 hours before the event for confirmed guests ([venue policy](backend/lambda/event_policy.py)). |
| Door check-in | Record who actually attended, distinguish members from non-member guests and use attendance history for future invitations. |

I designed the platform around one active event at a time, with past event records available when planning the next one.

## Engineering decisions

The difficult part is keeping the guest list accurate when several things happen at once. A member may confirm, cancel or change a +1 just as another invitation wave is being prepared.

- **Consistent guest counts:** DynamoDB conditional writes, transactions and revision-aware reconciliation protect [capacity and RSVP changes](backend/lambda/invite_capacity.py) from conflicting or stale updates.
- **Reliable invitations:** The [invitation handler](backend/lambda/invite_handler.py) excludes members already reserved as guests from later waves. The [sender](backend/lambda/invite_sender.py) revalidates eligibility at send time; job claims prevent competing manual and scheduled waves from processing the same job.
- **Safe retries:** Receipt and claim records reduce duplicate processing when SMS webhooks, scheduled jobs or Lambda invocations retry. [Check-in and related attendance updates](backend/lambda/attendance_store.py) are transactional.

## Architecture

I chose serverless AWS services because event activity is concentrated around invitations, RSVP deadlines and event day rather than requiring servers to run continuously.

```mermaid
flowchart TD
    Guest["Member or guest"]
    Host["Event host"]
    Site["Website and host dashboard<br/>Netlify frontend package"]
    Quo["Quo SMS"]
    Claude["Anthropic Claude"]

    Guest -->|Membership request| Site
    Host -->|Manage events and check in| Site
    Guest <-->|Text messages| Quo

    subgraph AWS["AWS"]
        Edge["CloudFront API distribution"]
        API["Regional API Gateway<br/>Protected by AWS WAF"]
        Functions["Python Lambda functions<br/>Membership, events, invitations,<br/>SMS and check-in"]
        Data[("DynamoDB<br/>Members, events and attendance")]
        Schedule["EventBridge Scheduler"]
        Secrets["Secrets Manager"]
        Metrics["CloudWatch"]
        Alerts["SNS alerts"]
        Photos["CloudFront photo distribution"]
        Bucket[("S3 photo storage")]

        Edge --> API --> Functions
        Functions <--> Data
        Functions -->|Create schedules| Schedule
        Schedule -->|Invoke| Functions
        Functions -->|Read credentials| Secrets
        Functions -.->|Logs and metrics| Metrics
        API -.->|Metrics| Metrics
        Data -.->|Metrics| Metrics
        Metrics --> Alerts
        Photos -->|Origin access control| Bucket
    end

    Site -->|HTTPS requests| Edge
    Guest -->|Photo requests| Photos
    Quo -->|Signed inbound webhooks| Edge
    Functions -->|Send SMS| Quo
    Functions <-->|Conversation context and response| Claude
```

The website and SMS messages use the same backend. Lambda functions apply the event rules, store guest-list changes in DynamoDB and call Claude when a conversation needs more than a fixed response. Photos have a separate delivery path.

| Component | Responsibility |
| --- | --- |
| HTML, CSS and JavaScript (Netlify package) | Public membership request page and host dashboard. |
| CloudFront, AWS WAF and API Gateway | CloudFront forwards HTTPS requests to the regional API Gateway protected by AWS WAF; API caching is disabled. |
| Python / AWS Lambda | Membership, invitations, SMS conversations, events and check-in. |
| DynamoDB | Member profiles, events, invitations, confirmations, guests and attendance history. On-demand capacity supports variable activity. |
| EventBridge Scheduler | Scheduled invitation waves, reminders and follow-ups. |
| Quo / Anthropic Claude | Quo delivers text messages; Claude provides conversational responses. |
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

