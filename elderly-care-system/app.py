import hmac
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config
from database import (
    create_assistance_request,
    create_caregiver_invitation,
    create_emergency_contact,
    create_service_visit,
    create_user,
    acknowledge_notification,
    get_assistance_requests,
    complete_daily_checkin,
    ensure_today_checkin,
    get_elderly_caregiver_links,
    get_checkin_events,
    get_checkin_schedule,
    get_latest_checkin_time,
    get_linked_caregiver_requests,
    get_linked_caregiver_service_visits,
    get_linked_caregiver_checkins,
    get_linked_caregiver_notifications,
    get_linked_caregiver_users,
    get_emergency_contacts,
    get_notification_for_acknowledgement,
    get_notifications,
    get_next_checkin_time,
    get_pending_caregiver_invitations,
    get_upcoming_service_visits,
    get_user_by_email,
    get_user_by_id,
    init_db,
    process_due_checkins,
    respond_to_caregiver_invitation,
    update_emergency_contact_consent,
    update_assistance_request_status,
    update_checkin_schedule,
    update_service_visit_status,
)
from notification_service import verify_acknowledgement_token

app = Flask(__name__)
app.config.from_object(Config)
with app.app_context():
    init_db()

ASSISTANCE_TYPES = {
    "Grocery Shopping",
    "Cleaning Assistance",
    "Medicine Pickup",
    "Bill Payment Assistance",
    "Other Household Help",
}
VISIT_TIMES = (
    "9:00 am",
    "10:00 am",
    "11:00 am",
    "1:00 pm",
    "2:00 pm",
    "3:00 pm",
)
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_PATTERN = re.compile(r"^\+?[0-9()\-\s]{7,24}$")
USER_ROLES = {
    "elderly": "Elderly User",
    "caregiver": "Caregiver",
}
CHECKIN_EVENT_LABELS = {
    "scheduled": "Check-in scheduled",
    "completed": "Checked in",
    "late_completed": "Late check-in completed",
    "overdue": "Grace period ended",
    "false_alarm_resolved": "Late alert acknowledged",
    "schedule_updated": "Schedule updated",
}
NOTIFICATION_STATUS_LABELS = {
    "pending": "Waiting to send",
    "sent": "Email sent; reading is not confirmed",
    "failed": "Email could not be sent",
}
MAX_REQUEST_DESCRIPTION_LENGTH = 300


def login_required(view):
    @wraps(view)
    def wrapped_view(**kwargs):
        if g.user is None:
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))
        return view(**kwargs)

    return wrapped_view


def roles_required(*allowed_roles):
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped_view(**kwargs):
            if g.user["role"] not in allowed_roles:
                abort(403)
            return view(**kwargs)

        return wrapped_view

    return decorator


def validate_text(field, label, max_length, required=True):
    value = request.form.get(field, "").strip()
    if required and not value:
        return None, f"{label} is required."
    if len(value) > max_length:
        return None, f"{label} must be {max_length} characters or fewer."
    return value, None


@app.context_processor
def inject_csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)
    return {"csrf_token": session["_csrf_token"]}


def parse_iso_date(value):
    try:
        parsed_date = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed_date if parsed_date.isoformat() == value else None


def format_checkin_datetime(value):
    if not value:
        return "Not recorded yet"
    parsed_datetime = datetime.fromisoformat(value).astimezone()
    return parsed_datetime.strftime("%a, %b %d at %I:%M %p").replace(" at 0", " at ")


def _render_caregiver_dashboard(user):
    linked_users = get_linked_caregiver_users(user["id"])
    for elderly_user in linked_users:
        ensure_today_checkin(elderly_user["id"])
        process_due_checkins(elderly_user["id"])

    requests_for_caregiver = get_linked_caregiver_requests(user["id"])
    visits_for_caregiver = get_linked_caregiver_service_visits(user["id"])
    today = date.today().isoformat()
    checkins_for_caregiver = get_linked_caregiver_checkins(user["id"], today)
    notifications_for_caregiver = get_linked_caregiver_notifications(user["id"])

    for assistance_request in requests_for_caregiver:
        preferred_date = assistance_request["preferred_date"]
        assistance_request["display_date"] = (
            date.fromisoformat(preferred_date).strftime("%a, %b %d")
            if preferred_date
            else "Not specified"
        )

    for visit in visits_for_caregiver:
        scheduled_date = date.fromisoformat(visit["visit_date"])
        visit["display_date"] = scheduled_date.strftime("%a, %b %d")

    checkin_status_labels = {
        "scheduled": "Pending",
        "completed": "Completed",
        "missed": "Overdue",
        "cancelled": "Cancelled",
    }
    for checkin in checkins_for_caregiver:
        checkin["display_status"] = checkin_status_labels.get(
            checkin["today_status"], "Not scheduled"
        )
        checkin["latest_display"] = format_checkin_datetime(
            checkin["latest_completed_time"]
        )

    for notification in notifications_for_caregiver:
        if notification["cancelled_at"]:
            notification["display_status"] = "Cancelled before sending"
        elif notification["resolved_at"]:
            notification["display_status"] = "Resolved after a late check-in"
        elif notification["acknowledged_at"]:
            notification["display_status"] = "Acknowledged by contact"
        else:
            notification["display_status"] = {
                "pending": "Waiting to send",
                "sent": "Sent; acknowledgement not recorded",
                "failed": "Email delivery failed",
            }[notification["status"]]
        notification["created_display"] = format_checkin_datetime(
            notification["created_at"]
        )
        notification["sent_display"] = format_checkin_datetime(
            notification["sent_at"]
        )
        notification["acknowledged_display"] = format_checkin_datetime(
            notification["acknowledged_at"]
        )

    summary = {
        "elderly_users": len(linked_users),
        "pending_requests": sum(
            item["status"] == "pending" for item in requests_for_caregiver
        ),
        "upcoming_visits": len(visits_for_caregiver),
        "completed_checkins": sum(
            item["today_status"] == "completed" for item in checkins_for_caregiver
        ),
        "overdue_checkins": sum(
            item["today_status"] == "missed" for item in checkins_for_caregiver
        ),
    }

    return render_template(
        "caregiver_dashboard.html",
        user=user,
        role_labels=USER_ROLES,
        today=today,
        summary=summary,
        linked_users=linked_users,
        caregiver_invitations=get_pending_caregiver_invitations(user["id"]),
        incoming_assistance_requests=requests_for_caregiver,
        incoming_service_visits=visits_for_caregiver,
        caregiver_checkins=checkins_for_caregiver,
        notification_history=notifications_for_caregiver,
    )


@app.before_request
def load_logged_in_user():
    user_id = session.get("user_id")
    g.user = get_user_by_id(user_id) if user_id is not None else None
    if user_id is not None and g.user is None:
        session.clear()


@app.before_request
def protect_post_requests():
    if request.method != "POST":
        return
    if request.endpoint == "acknowledge_contact_notification":
        # The signed, notification-scoped URL authenticates contacts without sessions.
        return
    expected_token = session.get("_csrf_token", "")
    submitted_token = request.form.get("_csrf_token", "")
    if not expected_token or not submitted_token or not hmac.compare_digest(
        expected_token, submitted_token
    ):
        abort(400)


@app.errorhandler(400)
def handle_bad_request(error):
    return (
        render_template(
            "error.html",
            title="Form expired",
            message="Please reload the page and submit the form again.",
        ),
        400,
    )


@app.errorhandler(403)
def handle_forbidden(error):
    return (
        render_template(
            "error.html",
            title="Access not permitted",
            message="This action is not available for your account.",
        ),
        403,
    )


@app.route("/")
def index():
    return render_template(
        "index.html",
        user=g.user,
        role_labels=USER_ROLES,
        assistance_types=sorted(ASSISTANCE_TYPES),
        visit_times=VISIT_TIMES,
        today=date.today().isoformat(),
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("dashboard"))

    email = ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            flash("Enter both your email address and password.", "error")
        elif not EMAIL_PATTERN.fullmatch(email) or len(email) > 254:
            flash("Enter a valid email address.", "error")
        elif len(password) > 128:
            flash("Password must be 128 characters or fewer.", "error")
        else:
            user = get_user_by_email(email)
            if user is None or not check_password_hash(user["password_hash"], password):
                flash("Email or password is incorrect.", "error")
            else:
                session.clear()
                session["user_id"] = user["id"]
                session.permanent = True
                session["_csrf_token"] = secrets.token_urlsafe(32)
                flash("You are now logged in.", "success")
                return redirect(url_for("dashboard"))

    return render_template("login.html", email=email)


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user is not None:
        return redirect(url_for("dashboard"))

    name = ""
    email = ""
    phone = ""
    role = "elderly"
    if request.method == "POST":
        name, name_error = validate_text("name", "Name", 80)
        email, email_error = validate_text("email", "Email address", 254)
        phone, phone_error = validate_text("phone", "Phone number", 24)
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip()
        phone_digits = re.sub(r"\D", "", phone or "")

        if name_error:
            flash(name_error, "error")
        elif email_error:
            flash(email_error, "error")
        elif not EMAIL_PATTERN.fullmatch(email):
            flash("Enter a valid email address.", "error")
        elif phone_error:
            flash(phone_error, "error")
        elif not PHONE_PATTERN.fullmatch(phone) or not 7 <= len(phone_digits) <= 15:
            flash("Enter a valid phone number with 7 to 15 digits.", "error")
        elif len(password) < 8 or len(password) > 128:
            flash("Password must be between 8 and 128 characters.", "error")
        elif role not in USER_ROLES:
            flash("Choose Elderly User or Caregiver as your role.", "error")
        else:
            email = email.lower()
            try:
                create_user(
                    name,
                    email,
                    generate_password_hash(password),
                    phone=phone,
                    role=role,
                )
            except sqlite3.IntegrityError:
                flash("An account with that email address already exists.", "error")
            else:
                flash("Your account has been created. Please log in.", "success")
                return redirect(url_for("login"))

    return render_template(
        "register.html",
        name=name or "",
        email=email or "",
        phone=phone or "",
        role=role,
        role_labels=USER_ROLES,
    )


@app.route("/dashboard")
@login_required
def dashboard():
    if g.user["role"] == "caregiver":
        return _render_caregiver_dashboard(g.user)

    visits = get_upcoming_service_visits(g.user["id"])
    for visit in visits:
        scheduled_date = date.fromisoformat(visit["visit_date"])
        visit["display_date"] = scheduled_date.strftime("%a, %b %d")
        visit["visit_day"] = scheduled_date.strftime("%d")
        visit["visit_month"] = scheduled_date.strftime("%b")

    is_elderly = g.user["role"] == "elderly"
    incoming_service_visits = (
        get_linked_caregiver_service_visits(g.user["id"]) if not is_elderly else []
    )
    for visit in incoming_service_visits:
        scheduled_date = date.fromisoformat(visit["visit_date"])
        visit["display_date"] = scheduled_date.strftime("%a, %b %d")
        visit["visit_day"] = scheduled_date.strftime("%d")
        visit["visit_month"] = scheduled_date.strftime("%b")

    today_checkin = None
    checkin_schedule = None
    checkin_history = []
    designated_contacts = []
    notification_history = []
    next_checkin_display = "Not scheduled"
    latest_checkin_display = "No check-in recorded yet"
    grace_deadline_display = None
    if is_elderly:
        designated_contacts = get_emergency_contacts(g.user["id"])
        notification_history = get_notifications(g.user["id"])
        for notification in notification_history:
            if notification["cancelled_at"]:
                notification["display_status"] = "Not sent; authorization withdrawn"
            elif notification["resolved_at"]:
                notification["display_status"] = "Resolved after a late check-in"
            elif notification["acknowledged_at"]:
                notification["display_status"] = "Acknowledged by contact"
            else:
                notification["display_status"] = NOTIFICATION_STATUS_LABELS[
                    notification["status"]
                ]
            notification["display_time"] = format_checkin_datetime(
                notification["created_at"]
            )
        checkin_schedule = get_checkin_schedule(g.user["id"])
        ensure_today_checkin(g.user["id"])
        process_due_checkins(g.user["id"])
        today_checkin = ensure_today_checkin(g.user["id"])
        next_checkin_display = format_checkin_datetime(
            get_next_checkin_time(g.user["id"]).isoformat()
        )
        latest_checkin_display = format_checkin_datetime(
            get_latest_checkin_time(g.user["id"])
        )
        if today_checkin is not None:
            today_checkin["display_status"] = {
                "scheduled": "Pending",
                "completed": "Completed",
                "missed": "Overdue",
                "cancelled": "Cancelled",
            }.get(today_checkin["status"], "Pending")
            scheduled_time = datetime.fromisoformat(today_checkin["scheduled_time"])
            grace_deadline_display = format_checkin_datetime(
                (
                    scheduled_time
                    + timedelta(minutes=today_checkin["grace_period_minutes"])
                ).isoformat()
            )
        checkin_history = get_checkin_events(g.user["id"])
        for event in checkin_history:
            event["display_event"] = CHECKIN_EVENT_LABELS[event["event_type"]]
            event["display_time"] = format_checkin_datetime(event["occurred_at"])

    return render_template(
        "dashboard.html",
        user=g.user,
        role_labels=USER_ROLES,
        visits=visits,
        incoming_service_visits=incoming_service_visits,
        assistance_requests=get_assistance_requests(g.user["id"]),
        incoming_assistance_requests=(
            get_linked_caregiver_requests(g.user["id"]) if not is_elderly else []
        ),
        caregiver_invitations=(
            get_pending_caregiver_invitations(g.user["id"])
            if not is_elderly
            else []
        ),
        caregiver_links=(
            get_elderly_caregiver_links(g.user["id"]) if is_elderly else []
        ),
        today_checkin=today_checkin,
        checkin_schedule=checkin_schedule,
        checkin_history=checkin_history,
        designated_contacts=designated_contacts,
        notification_history=notification_history,
        next_checkin_display=next_checkin_display,
        latest_checkin_display=latest_checkin_display,
        grace_deadline_display=grace_deadline_display,
        assistance_types=sorted(ASSISTANCE_TYPES),
        visit_times=VISIT_TIMES,
        today=date.today().isoformat(),
    )


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))


@app.route("/assistance-requests", methods=["POST"])
@login_required
def assistance_requests():
    service_type = request.form.get("type", "").strip()
    description, description_error = validate_text(
        "description", "Description", MAX_REQUEST_DESCRIPTION_LENGTH
    )
    preferred_date_value = request.form.get("preferred_date", "").strip()
    preferred_date = (
        parse_iso_date(preferred_date_value) if preferred_date_value else None
    )

    if service_type not in ASSISTANCE_TYPES:
        flash("Choose a valid type of household assistance.", "error")
    elif description_error:
        flash(description_error, "error")
    elif len(description) < 5:
        flash("Description must be at least 5 characters long.", "error")
    elif not preferred_date_value:
        flash("Choose a preferred date.", "error")
    elif preferred_date is None:
        flash("Choose a valid preferred date.", "error")
    elif preferred_date is not None and preferred_date < date.today():
        flash("Preferred date cannot be in the past.", "error")
    else:
        create_assistance_request(
            g.user["id"],
            service_type,
            description,
            preferred_date.isoformat(),
        )
        flash("Your assistance request has been submitted.", "success")
    return redirect(url_for("dashboard"))


@app.route("/caregiver-invitations", methods=["POST"])
@roles_required("elderly")
def caregiver_invitation():
    caregiver_email, email_error = validate_text(
        "caregiver_email", "Caregiver email address", 254
    )
    if email_error:
        flash(email_error, "error")
    elif not EMAIL_PATTERN.fullmatch(caregiver_email):
        flash("Enter a valid caregiver email address.", "error")
    else:
        try:
            create_caregiver_invitation(
                g.user["id"], caregiver_email.strip().lower()
            )
        except ValueError as error:
            flash(str(error), "error")
        else:
            flash("Caregiver invitation sent. They must accept before seeing requests.", "success")
    return redirect(url_for("dashboard") + "#contacts")


@app.route(
    "/caregiver-invitations/<int:invitation_id>/respond", methods=["POST"]
)
@roles_required("caregiver")
def caregiver_invitation_response(invitation_id):
    response_value = request.form.get("response", "").strip()
    if response_value not in {"accept", "decline"}:
        flash("Choose whether to accept or decline the invitation.", "error")
    elif not respond_to_caregiver_invitation(
        invitation_id, g.user["id"], response_value == "accept"
    ):
        abort(403)
    else:
        status_text = "accepted" if response_value == "accept" else "declined"
        flash(f"The caregiver invitation has been {status_text}.", "success")
    return redirect(url_for("dashboard"))


@app.route(
    "/assistance-requests/<int:request_id>/status", methods=["POST"]
)
@roles_required("elderly", "caregiver")
def assistance_request_status(request_id):
    new_status = request.form.get("status", "").strip()
    if new_status not in {"accepted", "in_progress", "completed", "cancelled"}:
        flash("Choose a valid request status.", "error")
        return redirect(url_for("dashboard"))

    if not update_assistance_request_status(
        request_id, g.user["id"], g.user["role"], new_status
    ):
        abort(403)
    flash("The assistance request status has been updated.", "success")
    return redirect(url_for("dashboard"))


@app.route("/service-visits", methods=["POST"])
@roles_required("elderly")
def service_visits():
    service_type = request.form.get("service_type", "").strip()
    visit_date_value = request.form.get("date", "").strip()
    visit_time = request.form.get("time", "").strip()

    visit_date = parse_iso_date(visit_date_value)

    if visit_date is None:
        flash("Choose a valid visit date.", "error")
    elif visit_date < date.today():
        flash("Visit date cannot be in the past.", "error")
    elif service_type not in ASSISTANCE_TYPES:
        flash("Choose a valid service type.", "error")
    elif visit_time not in VISIT_TIMES:
        flash("Choose a valid visit time.", "error")
    elif datetime.combine(
        visit_date, datetime.strptime(visit_time.upper(), "%I:%M %p").time()
    ) <= datetime.now():
        flash("Visit date and time must be in the future.", "error")
    else:
        instructions, instructions_error = validate_text(
            "instructions", "Instructions", MAX_REQUEST_DESCRIPTION_LENGTH,
            required=False,
        )
        if instructions_error:
            flash(instructions_error, "error")
        else:
            create_service_visit(
                g.user["id"],
                service_type,
                visit_date.isoformat(),
                visit_time,
                instructions or "",
            )
            flash("Your visit request has been saved.", "success")
    return redirect(url_for("dashboard"))


@app.route("/service-visits/<int:visit_id>/status", methods=["POST"])
@roles_required("elderly", "caregiver")
def service_visit_status(visit_id):
    new_status = request.form.get("status", "").strip()
    if new_status not in {"confirmed", "completed", "cancelled"}:
        flash("Choose a valid appointment status.", "error")
        return redirect(url_for("dashboard"))

    result = update_service_visit_status(
        visit_id, g.user["id"], g.user["role"], new_status
    )
    if result == "conflict":
        flash(
            "You already have a confirmed appointment at that date and time.",
            "error",
        )
    elif result != "updated":
        abort(403)
    else:
        flash("The service visit status has been updated.", "success")
    return redirect(url_for("dashboard"))


@app.route("/designated-contacts", methods=["POST"])
@roles_required("elderly")
def designated_contacts():
    contact_name, name_error = validate_text("contact_name", "Contact name", 80)
    contact_email, email_error = validate_text("contact_email", "Email address", 254)
    relationship, relationship_error = validate_text(
        "relationship", "Relationship", 50
    )

    if name_error:
        flash(name_error, "error")
    elif email_error:
        flash(email_error, "error")
    elif not EMAIL_PATTERN.fullmatch(contact_email):
        flash("Enter a valid contact email address.", "error")
    elif relationship_error:
        flash(relationship_error, "error")
    elif request.form.get("email_consent") != "yes":
        flash("Confirm your consent before enabling contact email alerts.", "error")
    else:
        create_emergency_contact(
            g.user["id"],
            contact_name,
            relationship,
            contact_email=contact_email.lower(),
            consent_status="consented",
        )
        flash(
            "Designated contact added. Email alerts are enabled with your consent.",
            "success",
        )
    return redirect(url_for("dashboard") + "#designated-contacts")


@app.route(
    "/designated-contacts/<int:contact_id>/consent",
    methods=["POST"],
)
@roles_required("elderly")
def designated_contact_consent(contact_id):
    consent_status = request.form.get("consent_status", "").strip()
    if consent_status not in {"consented", "declined"}:
        flash("Choose whether email alerts are enabled for this contact.", "error")
    elif not update_emergency_contact_consent(
        contact_id, g.user["id"], consent_status
    ):
        abort(404)
    elif consent_status == "consented":
        flash("Email alerts are enabled for this contact.", "success")
    else:
        flash(
            "Email alerts are disabled. Unsent alerts for this contact were cancelled.",
            "success",
        )
    return redirect(url_for("dashboard") + "#designated-contacts")


@app.route(
    "/notifications/<int:notification_id>/acknowledge/"
    "<int:contact_id>/<token>",
    methods=["GET", "POST"],
)
def acknowledge_contact_notification(notification_id, contact_id, token):
    if not verify_acknowledgement_token(token, notification_id, contact_id):
        abort(404)
    notification = get_notification_for_acknowledgement(
        notification_id, contact_id
    )
    if notification is None:
        abort(404)

    if request.method == "POST" and notification["status"] == "sent":
        acknowledge_notification(notification_id, contact_id)
        notification = get_notification_for_acknowledgement(
            notification_id, contact_id
        )

    return render_template(
        "notification_acknowledgement.html",
        notification=notification,
        can_acknowledge=(
            notification["status"] == "sent"
            and notification["acknowledged_at"] is None
        ),
    )


@app.route("/daily-check-in", methods=["POST"])
@roles_required("elderly")
def daily_check_in():
    ensure_today_checkin(g.user["id"])
    process_due_checkins(g.user["id"])
    result = complete_daily_checkin(g.user["id"])
    if result == "completed":
        flash("Thank you. Your daily check-in has been recorded.", "success")
    elif result == "late":
        flash(
            "Thanks for checking in. Your status is updated and any late alert is acknowledged. This does not mean there was an emergency.",
            "success",
        )
    elif result == "already_completed":
        flash("Your check-in for today is already recorded.", "info")
    else:
        flash("Today's check-in could not be updated. Please reload and try again.", "error")
    return redirect(url_for("dashboard"))


@app.route("/checkin-schedule", methods=["POST"])
@roles_required("elderly")
def checkin_schedule():
    daily_time = request.form.get("daily_time", "").strip()
    grace_value = request.form.get("grace_period_minutes", "").strip()

    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", daily_time):
        flash("Choose a valid daily check-in time.", "error")
    else:
        try:
            grace_period_minutes = int(grace_value)
        except ValueError:
            flash("Enter a grace period from 5 to 240 minutes.", "error")
        else:
            if not 5 <= grace_period_minutes <= 240:
                flash("Enter a grace period from 5 to 240 minutes.", "error")
            elif update_checkin_schedule(
                g.user["id"], daily_time, grace_period_minutes
            ):
                flash(
                    "Your check-in schedule is saved. Any check-in already scheduled for today stays at its current time.",
                    "success",
                )
            else:
                flash("Your check-in schedule could not be saved.", "error")
    return redirect(url_for("dashboard") + "#checkin-settings")


if __name__ == "__main__":
    app.run(debug=app.config["DEBUG"])
