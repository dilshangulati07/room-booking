from datetime import timedelta

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

from . import booking_utils

ACTIVE_STATES = ("requested", "confirmed")
CLOSED_STATES = ("cancelled", "completed")
# Context key that lets our own methods change 'state' (users must use the buttons).
STATE_CTX = "booking_state_change"
# Fields the mail framework may write on a closed booking (chatter, activities).
ALWAYS_WRITABLE_PREFIXES = ("message_", "activity_")


class BookingBooking(models.Model):
    _name = "booking.booking"
    _description = "Room / Equipment Booking"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "start desc, id desc"

    name = fields.Char(string="Reference", required=True, readonly=True, copy=False, default="New")
    subject = fields.Char(required=True, tracking=True, help="What the booking is for, e.g. 'Sprint planning'.")
    resource_id = fields.Many2one(
        "booking.resource", string="Resource", required=True, index=True, tracking=True,
        domain="[('active', '=', True)]")
    resource_type = fields.Selection(related="resource_id.resource_type")
    requires_check_in = fields.Boolean(related="resource_id.requires_check_in")
    color = fields.Integer(related="resource_id.color")

    user_id = fields.Many2one(
        "res.users", string="Booked By", required=True, index=True, tracking=True,
        default=lambda self: self.env.user)
    partner_ids = fields.Many2many(
        "res.partner", string="Attendees",
        help="People attending. They get the calendar invitation when the booking is confirmed.")
    note = fields.Html()

    start = fields.Datetime(required=True, tracking=True, index=True)
    stop = fields.Datetime(string="End", required=True, tracking=True, index=True)
    duration = fields.Float(compute="_compute_duration", string="Duration (h)")

    state = fields.Selection(
        [("requested", "Requested"), ("confirmed", "Confirmed"),
         ("cancelled", "Cancelled"), ("completed", "Completed")],
        default="requested", required=True, readonly=True, copy=False, index=True, tracking=True)
    cancel_reason = fields.Selection(
        [("user", "Cancelled by the organiser"), ("manager", "Cancelled by a manager"),
         ("no_show", "No-show (not checked in)"), ("expired", "Not approved before the start")],
        readonly=True, copy=False, tracking=True)
    checked_in = fields.Boolean(readonly=True, copy=False, tracking=True)
    checked_in_at = fields.Datetime(readonly=True, copy=False)
    reminder_sent = fields.Boolean(readonly=True, copy=False)
    event_id = fields.Many2one("calendar.event", string="Calendar Event", readonly=True, copy=False,
                               ondelete="set null")

    # UI helpers (not stored): drive which buttons a person sees.
    is_owner = fields.Boolean(compute="_compute_ui_flags")
    can_approve = fields.Boolean(compute="_compute_ui_flags")

    _sql_constraints = [
        ("stop_after_start", "CHECK(stop > start)", "The end must be after the start."),
    ]

    # ------------------------------------------------------------------ compute
    @api.depends("start", "stop")
    def _compute_duration(self):
        for b in self:
            b.duration = (b.stop - b.start).total_seconds() / 3600 if b.start and b.stop else 0.0

    @api.depends_context("uid")
    def _compute_ui_flags(self):
        manager = self._is_manager()
        for b in self:
            b.is_owner = b.user_id == self.env.user
            b.can_approve = manager

    @api.depends("name", "subject")
    def _compute_display_name(self):
        for b in self:
            b.display_name = f"{b.name} · {b.subject}" if b.subject else b.name

    def _is_manager(self):
        return self.env.su or self.env.user.has_group("room_booking.group_booking_manager")

    # ---------------------------------------------------------- core rules
    def _find_conflicts(self, resource=None, start=None, stop=None, limit=None):
        """Active bookings on the same resource that overlap [start, stop).
        sudo(): conflicts must count every booking, whatever the record rules
        let the current person see."""
        self.ensure_one()
        resource = resource or self.resource_id
        start, stop = start or self.start, stop or self.stop
        domain = [
            ("resource_id", "=", resource.id),
            ("state", "in", ACTIVE_STATES),
            ("start", "<", stop),   # same test as booking_utils.overlaps
            ("stop", ">", start),
        ]
        if self._origin.id:  # editing an existing booking: don't clash with itself
            domain.append(("id", "!=", self._origin.id))
        return self.sudo().search(domain, order="start", limit=limit)

    def _lock_resources(self):
        """Serialise bookings per resource.

        Two people saving overlapping bookings at the same moment would each
        pass the check, because neither transaction can see the other's
        uncommitted row. Touching the resource row makes the second
        transaction wait for the first; under Odoo's REPEATABLE READ isolation
        it then fails with a serialization error, Odoo retries the request,
        and the retry sees the first booking and is refused cleanly."""
        if self.resource_id:
            self.env.cr.execute(
                "UPDATE booking_resource SET id = id WHERE id IN %s", [tuple(self.resource_id.ids)])

    @api.constrains("resource_id", "start", "stop", "state")
    def _check_overlap(self):
        active = self.filtered(lambda b: b.state in ACTIVE_STATES)
        active._lock_resources()
        for b in active:
            clash = b._find_conflicts(limit=1)
            if clash:
                raise ValidationError(b._conflict_message(clash))

    @api.constrains("resource_id", "start", "stop", "state")
    def _check_opening_hours(self):
        for b in self.filtered(lambda b: b.state in ACTIVE_STATES):
            res = b.resource_id
            if not booking_utils.fits_windows(b.start, b.stop, res._windows(), res.tz):
                raise ValidationError(_(
                    "%(res)s can only be booked within its opening hours (%(hours)s, %(tz)s time). "
                    "A booking must fit inside one opening window.",
                    res=res.name, hours=res.availability_text, tz=res.tz))

    @api.constrains("resource_id", "partner_ids", "user_id")
    def _check_capacity(self):
        for b in self:
            cap = b.resource_id.capacity
            people = len(b.partner_ids | b.user_id.partner_id)
            if cap and people > cap:
                raise ValidationError(_(
                    "%(res)s holds %(cap)s people, but this booking has %(n)s (including the organiser).",
                    res=b.resource_id.name, cap=cap, n=people))

    def _fmt(self, dt):
        """Datetime as text in the resource's timezone."""
        tz = self.resource_id.tz or "UTC"
        return booking_utils.to_local(dt, tz).strftime("%a %d %b %H:%M")

    def _conflict_message(self, clash):
        """Refusal text that also says what *would* work."""
        self.ensure_one()
        msg = _("%(res)s is already booked from %(s)s to %(e)s (%(ref)s, %(who)s).",
                res=self.resource_id.name, s=self._fmt(clash.start), e=clash._fmt(clash.stop),
                ref=clash.name, who=clash.user_id.name)
        hints = []
        slot = self._next_free_slot()
        if slot:
            hints.append(_("The next free %(d)s slot on %(res)s starts %(s)s.",
                           d=self._duration_text(), res=self.resource_id.name, s=self._fmt(slot)))
        alternatives = self._free_alternatives()
        if alternatives:
            hints.append(_("Free at the same time: %s.", ", ".join(alternatives.mapped("name"))))
        return "\n".join([msg] + hints)

    def _duration_text(self):
        minutes = int((self.stop - self.start).total_seconds() // 60)
        return f"{minutes // 60}h{minutes % 60:02d}" if minutes >= 60 else f"{minutes} min"

    def _next_free_slot(self, resource=None):
        """First start time from this booking's start where the same length fits."""
        self.ensure_one()
        resource = resource or self.resource_id
        horizon = self.start + timedelta(days=15)
        busy = self.sudo().search([
            ("resource_id", "=", resource.id), ("state", "in", ACTIVE_STATES),
            ("stop", ">", self.start), ("start", "<", horizon),
            ("id", "!=", self._origin.id or 0),
        ])
        earliest = max(self.start, fields.Datetime.now())
        return booking_utils.next_free_slot(
            self.stop - self.start, earliest, resource._windows(),
            [(b.start, b.stop) for b in busy], resource.tz)

    def _free_alternatives(self, limit=3):
        """Other active resources of the same type that are open, big enough
        and free for exactly this time."""
        self.ensure_one()
        people = len(self.partner_ids | self.user_id.partner_id)
        candidates = self.env["booking.resource"].sudo().search([
            ("id", "!=", self.resource_id.id),
            ("resource_type", "=", self.resource_id.resource_type),
        ])
        free = candidates.filtered(
            lambda r: (not r.capacity or r.capacity >= people)
            and booking_utils.fits_windows(self.start, self.stop, r._windows(), r.tz)
            and not self._find_conflicts(resource=r, limit=1))
        return free[:limit]

    @api.onchange("resource_id", "start", "stop")
    def _onchange_warn_conflict(self):
        """Warn while the form is being filled in, before the save is refused."""
        if not (self.resource_id and self.start and self.stop) or self.stop <= self.start:
            return
        clash = self._find_conflicts(limit=1)
        if clash:
            return {"warning": {"title": _("Already booked"), "message": self._conflict_message(clash)}}
        res = self.resource_id
        if not booking_utils.fits_windows(self.start, self.stop, res._windows(), res.tz):
            return {"warning": {"title": _("Outside opening hours"),
                                "message": _("%(res)s is open %(hours)s.", res=res.name,
                                             hours=res.availability_text)}}

    # ---------------------------------------------------------- CRUD
    @api.model_create_multi
    def create(self, vals_list):
        now = fields.Datetime.now()
        for vals in vals_list:
            if "state" in vals and not self.env.context.get(STATE_CTX) and not self.env.su:
                raise UserError(_("New bookings always start as 'Requested'."))
            if vals.get("name", "New") == "New":
                vals["name"] = self.env["ir.sequence"].sudo().next_by_code("booking.booking") or "New"
            start = fields.Datetime.to_datetime(vals.get("start"))
            if start and start < now - timedelta(minutes=5) and not self.env.su:
                raise UserError(_("You can't book a time that has already passed."))
        bookings = super().create(vals_list)
        for b in bookings:
            if b.resource_id.requires_approval:
                b._schedule_approval()
            else:
                b._set_state("confirmed")
                b._sync_event()
                b.message_post(body=_("Confirmed automatically: %s doesn't need approval.", b.resource_id.name))
        return bookings

    def write(self, vals):
        if self.env.context.get(STATE_CTX):
            return super().write(vals)
        if "state" in vals:
            raise UserError(_("Use the buttons (Confirm, Cancel, Check in…) to change a booking's status."))
        business_keys = [k for k in vals if not k.startswith(ALWAYS_WRITABLE_PREFIXES)]
        if business_keys and not self.env.su and any(b.state in CLOSED_STATES for b in self):
            raise UserError(_("Cancelled or completed bookings can't be changed. Make a new booking instead."))

        retime = {"start", "stop", "resource_id"} & set(vals)
        if retime and not self.env.su and vals.get("start"):
            if fields.Datetime.to_datetime(vals["start"]) < fields.Datetime.now() - timedelta(minutes=5):
                raise UserError(_("You can't move a booking into the past."))
        was_confirmed = self.filtered(lambda b: b.state == "confirmed") if retime else self.browse()
        manager = self._is_manager()

        res = super().write(vals)

        if retime:
            self.with_context(**{STATE_CTX: True}).write({"reminder_sent": False, "checked_in": False})
            for b in was_confirmed:
                if not manager and b.resource_id.requires_approval:
                    # A confirmed slot was approved for a specific time and place.
                    b._set_state("requested")
                    b._remove_event()
                    b._schedule_approval()
                    b.message_post(body=_("Time or resource changed: the booking needs approval again."))
                else:
                    b._sync_event()
        elif "partner_ids" in vals or "subject" in vals:
            self.filtered(lambda b: b.state == "confirmed" and b.event_id)._sync_event()
        return res

    def unlink(self):
        if not self.env.su and any(b.state in ("confirmed", "completed") for b in self):
            raise UserError(_("Confirmed or completed bookings are kept for the record. Cancel them instead."))
        self._remove_event()
        return super().unlink()

    # ---------------------------------------------------------- lifecycle
    def _set_state(self, new_state, reason=False):
        for b in self:
            if not booking_utils.can_move(b.state, new_state):
                raise UserError(_("A %(old)s booking can't become %(new)s.",
                                  old=dict(self._fields["state"].selection)[b.state],
                                  new=dict(self._fields["state"].selection)[new_state]))
        vals = {"state": new_state}
        if new_state == "cancelled":
            vals["cancel_reason"] = reason or "user"
        self.with_context(**{STATE_CTX: True}).write(vals)

    def _check_owner_or_manager(self):
        if self._is_manager():
            return
        if any(b.user_id != self.env.user for b in self):
            raise AccessError(_("Only the person who made the booking or a booking manager can do this."))

    def action_confirm(self):
        if not self._is_manager():
            raise AccessError(_("Only booking managers can confirm bookings."))
        self._set_state("confirmed")
        for b in self:
            b._sync_event()
            b.activity_feedback(["mail.mail_activity_data_todo"], feedback=_("Confirmed"))
            b.message_post(body=_("Booking confirmed."), partner_ids=b.user_id.partner_id.ids,
                           subtype_xmlid="mail.mt_note")
        return True

    def action_cancel(self):
        self._check_owner_or_manager()
        for b in self:
            reason = "user" if b.user_id == self.env.user else "manager"
            b._set_state("cancelled", reason)
        self._remove_event()
        self.sudo().activity_unlink(["mail.mail_activity_data_todo"])
        return True

    def action_check_in(self):
        self._check_owner_or_manager()
        now = fields.Datetime.now()
        for b in self:
            if b.state != "confirmed":
                raise UserError(_("Only confirmed bookings can be checked in."))
            if not (b.start - timedelta(minutes=15) <= now <= b.stop):
                raise UserError(_("Check-in opens 15 minutes before the start and closes at the end."))
        self.with_context(**{STATE_CTX: True}).write({"checked_in": True, "checked_in_at": now})
        return True

    def action_complete(self):
        if not self._is_manager():
            raise AccessError(_("Only booking managers can complete bookings early."))
        self._set_state("completed")
        return True

    def action_open_event(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "calendar.event",
                "res_id": self.event_id.id, "view_mode": "form", "target": "current"}

    # ---------------------------------------------------------- integrations
    def _sync_event(self):
        """Mirror a confirmed booking as a calendar.event for the organiser and attendees."""
        Event = self.env["calendar.event"].sudo()
        for b in self:
            vals = {
                "name": f"{b.resource_id.name}: {b.subject}",
                "start": b.start,
                "stop": b.stop,
                "allday": False,
                "user_id": b.user_id.id,
                "partner_ids": [(6, 0, (b.partner_ids | b.user_id.partner_id).ids)],
                "location": b.resource_id.location or b.resource_id.name,
                "description": _("Booking %s", b.name),
            }
            if b.event_id:
                b.event_id.sudo().write(vals)
            else:
                b.with_context(**{STATE_CTX: True}).write({"event_id": Event.create(vals).id})

    def _remove_event(self):
        events = self.mapped("event_id")
        if events:
            self.with_context(**{STATE_CTX: True}).write({"event_id": False})
            events.sudo().unlink()

    def _schedule_approval(self):
        for b in self.filtered(lambda b: b.resource_id.approver_id):
            b.activity_schedule(
                "mail.mail_activity_data_todo",
                date_deadline=fields.Date.context_today(b),
                summary=_("Approve booking"),
                note=_("%(who)s asks for %(res)s, %(s)s – %(e)s.", who=b.user_id.name,
                       res=b.resource_id.name, s=b._fmt(b.start), e=b._fmt(b.stop)),
                user_id=b.resource_id.approver_id.id)

    # ---------------------------------------------------------- scheduled job
    @api.model
    def _cron_booking_maintenance(self):
        """Runs every 5 minutes (data/cron.xml). Order matters:
        1. requested bookings whose start has passed -> cancelled (expired)
        2. confirmed, check-in required, not checked in after the grace -> cancelled (no-show)
        3. confirmed bookings that have ended -> completed
        4. reminders for confirmed bookings starting within the next hour"""
        now = fields.Datetime.now()
        Booking = self.sudo()

        expired = Booking.search([("state", "=", "requested"), ("start", "<=", now)])
        for b in expired:
            b._set_state("cancelled", "expired")
            b.activity_unlink(["mail.mail_activity_data_todo"])
            b.message_post(body=_("Cancelled automatically: it was not approved before the start."),
                           partner_ids=b.user_id.partner_id.ids, subtype_xmlid="mail.mt_note")

        candidates = Booking.search([("state", "=", "confirmed"), ("checked_in", "=", False),
                                     ("resource_id.requires_check_in", "=", True), ("start", "<=", now)])
        for b in candidates:
            if b.start + timedelta(minutes=b.resource_id.check_in_grace) <= now:
                b._set_state("cancelled", "no_show")
                b._remove_event()
                b.message_post(body=_("Cancelled automatically as a no-show, so others can use the slot."),
                               partner_ids=b.user_id.partner_id.ids, subtype_xmlid="mail.mt_note")

        Booking.search([("state", "=", "confirmed"), ("stop", "<=", now)])._set_state("completed")

        soon = Booking.search([("state", "=", "confirmed"), ("reminder_sent", "=", False),
                               ("start", ">", now), ("start", "<=", now + timedelta(hours=1))])
        for b in soon:
            body = _("Reminder: %(res)s is booked for you at %(s)s.", res=b.resource_id.name, s=b._fmt(b.start))
            if b.requires_check_in:
                body += " " + _("Please check in within %s minutes of the start.", b.resource_id.check_in_grace)
            b.message_post(body=body, partner_ids=b.user_id.partner_id.ids, subtype_xmlid="mail.mt_note")
        soon.with_context(**{STATE_CTX: True}).write({"reminder_sent": True})
        return True
