from odoo import api, fields, models, _
from odoo.exceptions import ValidationError
from odoo.addons.base.models.res_partner import _tz_get

from . import booking_utils

WEEKDAYS = [
    ("0", "Monday"), ("1", "Tuesday"), ("2", "Wednesday"), ("3", "Thursday"),
    ("4", "Friday"), ("5", "Saturday"), ("6", "Sunday"),
]


class BookingResource(models.Model):
    """Something people can book: a meeting room, a projector, a car..."""
    _name = "booking.resource"
    _description = "Bookable Resource"
    _inherit = ["mail.thread"]
    _order = "sequence, name"

    name = fields.Char(required=True, tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True, tracking=True)
    resource_type = fields.Selection(
        [("room", "Room"), ("equipment", "Equipment")],
        string="Type", required=True, default="room", tracking=True)
    location = fields.Char(help="Shown on the booking and on the calendar event.")
    capacity = fields.Integer(
        help="Maximum number of people, including the organiser. 0 means no limit "
             "(useful for equipment).")
    description = fields.Html()
    color = fields.Integer(string="Color Index")

    tz = fields.Selection(
        _tz_get, string="Timezone", required=True,
        default=lambda self: self.env.user.tz or "Asia/Bangkok",
        help="Opening hours are read in this timezone, so 08:00 means 08:00 at the "
             "resource's location whatever the timezone of the person booking.")
    availability_ids = fields.One2many(
        "booking.resource.availability", "resource_id", string="Opening Hours", copy=True)
    availability_text = fields.Char(compute="_compute_availability_text", string="Open")

    requires_approval = fields.Boolean(
        default=True, tracking=True,
        help="If set, new bookings stay 'Requested' until the approver confirms them. "
             "If not set, bookings are confirmed straight away.")
    approver_id = fields.Many2one(
        "res.users", string="Approver", tracking=True,
        domain=lambda self: [("groups_id", "in", self.env.ref("room_booking.group_booking_manager").id)],
        help="Gets a 'To approve' activity for each new booking. "
             "Leave empty to let any booking manager approve.")
    requires_check_in = fields.Boolean(
        string="Requires Check-in",
        help="If set, a confirmed booking that is not checked in within the grace "
             "period is cancelled as a no-show, so the slot is freed for others.")
    check_in_grace = fields.Integer(string="Grace (minutes)", default=15)

    booking_ids = fields.One2many("booking.booking", "resource_id", string="Bookings")
    upcoming_count = fields.Integer(compute="_compute_upcoming_count", string="Upcoming")

    _sql_constraints = [
        ("capacity_positive", "CHECK(capacity >= 0)", "Capacity cannot be negative."),
        ("grace_positive", "CHECK(check_in_grace >= 0)", "Grace period cannot be negative."),
    ]

    @api.depends("availability_ids.weekday", "availability_ids.hour_from", "availability_ids.hour_to")
    def _compute_availability_text(self):
        for res in self:
            res.availability_text = booking_utils.describe_windows(res._windows())

    def _compute_upcoming_count(self):
        now = fields.Datetime.now()
        data = self.env["booking.booking"]._read_group(
            [("resource_id", "in", self.ids), ("stop", ">=", now),
             ("state", "in", ("requested", "confirmed"))],
            ["resource_id"], ["__count"])
        counts = {resource.id: count for resource, count in data}
        for res in self:
            res.upcoming_count = counts.get(res.id, 0)

    def _windows(self):
        """Opening hours as plain tuples for booking_utils."""
        self.ensure_one()
        return [(int(a.weekday), a.hour_from, a.hour_to) for a in self.availability_ids]

    def action_view_bookings(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("room_booking.action_booking_all")
        action["domain"] = [("resource_id", "=", self.id)]
        action["context"] = {"default_resource_id": self.id, "search_default_filter_upcoming": 1}
        return action


class BookingResourceAvailability(models.Model):
    """One opening window, e.g. Monday 08:00-18:00. Several per day are allowed
    (e.g. 08:00-12:00 and 13:00-17:00 for a lunch break)."""
    _name = "booking.resource.availability"
    _description = "Resource Opening Hours"
    _order = "weekday, hour_from"

    resource_id = fields.Many2one("booking.resource", required=True, ondelete="cascade", index=True)
    weekday = fields.Selection(WEEKDAYS, required=True, default="0")
    hour_from = fields.Float(string="From", required=True, default=8.0)
    hour_to = fields.Float(string="To", required=True, default=18.0)

    @api.constrains("hour_from", "hour_to")
    def _check_hours(self):
        for line in self:
            if not (0 <= line.hour_from < line.hour_to <= 24):
                raise ValidationError(_(
                    "Opening hours must be between 00:00 and 24:00, and 'From' must be before 'To'."))

    @api.constrains("resource_id", "weekday", "hour_from", "hour_to")
    def _check_no_overlap(self):
        for line in self:
            same_day = line.resource_id.availability_ids.filtered(
                lambda o: o.id != line.id and o.weekday == line.weekday)
            for other in same_day:
                if line.hour_from < other.hour_to and line.hour_to > other.hour_from:
                    raise ValidationError(_(
                        "Opening hours on the same day must not overlap (%s).",
                        dict(WEEKDAYS)[line.weekday]))
