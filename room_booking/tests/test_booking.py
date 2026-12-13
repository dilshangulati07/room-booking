from datetime import datetime, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user

from ..models import booking_utils

BKK = "Asia/Bangkok"


def next_monday():
    """A Monday at least two days ahead, so every test booking is in the future."""
    today = datetime.utcnow().date()
    days = (7 - today.weekday()) % 7 or 7
    if days < 2:
        days += 7
    return today + timedelta(days=days)


@tagged("post_install", "-at_install")
class TestBooking(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True, no_mail_to_attendees=True))
        cls.manager = new_test_user(cls.env, login="bk_manager", groups="base.group_user,room_booking.group_booking_manager")
        cls.alice = new_test_user(cls.env, login="bk_alice", groups="base.group_user")
        cls.bob = new_test_user(cls.env, login="bk_bob", groups="base.group_user")
        weekdays = [(0, 0, {"weekday": str(d), "hour_from": 8.0, "hour_to": 18.0}) for d in range(5)]
        Resource = cls.env["booking.resource"]
        cls.room = Resource.create({
            "name": "Room A", "tz": BKK, "capacity": 4, "requires_approval": True,
            "approver_id": cls.manager.id, "availability_ids": weekdays})
        cls.room_b = Resource.create({
            "name": "Room B", "tz": BKK, "capacity": 10, "requires_approval": True, "availability_ids": weekdays})
        cls.projector = Resource.create({
            "name": "Projector", "resource_type": "equipment", "tz": BKK, "requires_approval": False,
            "requires_check_in": True, "check_in_grace": 15, "availability_ids": weekdays})
        cls.monday = next_monday()

    def at(self, hour, minute=0, day=0):
        """Bangkok local time on the test Monday (+day) -> naive UTC."""
        local = datetime.combine(self.monday + timedelta(days=day), datetime.min.time()).replace(hour=hour, minute=minute)
        return booking_utils.to_utc(local, BKK)

    def book(self, user, resource, h1, h2, **kw):
        vals = {"subject": "Test", "resource_id": resource.id, "start": self.at(h1), "stop": self.at(h2)}
        vals.update(kw)
        return self.env["booking.booking"].with_user(user).create(vals)

    # ------------------------------------------------------------ conflicts
    def test_overlap_is_refused_with_suggestion(self):
        self.book(self.alice, self.room, 10, 11)
        with self.assertRaises(ValidationError) as err:
            self.book(self.bob, self.room, 10, 12)
        msg = str(err.exception)
        self.assertIn("already booked", msg)
        self.assertIn("next free", msg)   # suggests 11:00
        self.assertIn("Room B", msg)      # free alternative of the same type

    def test_back_to_back_and_other_resource_are_fine(self):
        self.book(self.alice, self.room, 10, 11)
        self.book(self.bob, self.room, 11, 12)
        self.book(self.bob, self.room_b, 10, 11)

    def test_cancelled_booking_frees_the_slot(self):
        first = self.book(self.alice, self.room, 10, 11)
        first.with_user(self.alice).action_cancel()
        self.assertEqual(first.state, "cancelled")
        self.book(self.bob, self.room, 10, 11)

    def test_moving_into_a_taken_slot_is_refused(self):
        self.book(self.alice, self.room, 10, 11)
        mine = self.book(self.bob, self.room, 13, 14)
        with self.assertRaises(ValidationError):
            mine.with_user(self.bob).write({"start": self.at(10, 30), "stop": self.at(11, 30)})

    # ------------------------------------------------------------ opening hours
    def test_outside_opening_hours_is_refused(self):
        with self.assertRaises(ValidationError):
            self.book(self.alice, self.room, 7, 9)
        with self.assertRaises(ValidationError):
            self.book(self.alice, self.room, 17, 19)

    def test_weekend_is_refused(self):
        with self.assertRaises(ValidationError):
            self.env["booking.booking"].with_user(self.alice).create({
                "subject": "Sat", "resource_id": self.room.id,
                "start": self.at(10, day=5), "stop": self.at(11, day=5)})

    def test_capacity(self):
        partners = self.env["res.partner"].create([{"name": f"Guest {i}"} for i in range(4)])
        with self.assertRaises(ValidationError):
            self.book(self.alice, self.room, 10, 11, partner_ids=[(6, 0, partners.ids)])  # 4 + organiser = 5 > 4

    # ------------------------------------------------------------ lifecycle
    def test_approval_flow_and_calendar_event(self):
        b = self.book(self.alice, self.room, 10, 11)
        self.assertEqual(b.state, "requested")
        self.assertTrue(b.activity_ids, "the approver gets a to-do")
        with self.assertRaises(AccessError):
            b.with_user(self.alice).action_confirm()
        b.with_user(self.manager).action_confirm()
        self.assertEqual(b.state, "confirmed")
        self.assertTrue(b.event_id, "confirmed bookings appear in the calendar")
        self.assertIn(self.alice.partner_id, b.event_id.partner_ids)
        event = b.event_id
        b.with_user(self.alice).action_cancel()
        self.assertEqual(b.cancel_reason, "user")
        self.assertFalse(event.exists(), "cancelling removes the calendar event")
        with self.assertRaises(UserError):
            b.with_user(self.manager).action_confirm()   # cancelled can't come back

    def test_no_approval_needed_confirms_straight_away(self):
        b = self.book(self.alice, self.projector, 10, 11)
        self.assertEqual(b.state, "confirmed")

    def test_status_cannot_be_written_directly(self):
        b = self.book(self.alice, self.room, 10, 11)
        with self.assertRaises(UserError):
            b.with_user(self.manager).write({"state": "confirmed"})

    def test_changing_a_confirmed_booking_needs_approval_again(self):
        b = self.book(self.alice, self.room, 10, 11)
        b.with_user(self.manager).action_confirm()
        b.with_user(self.alice).write({"start": self.at(14), "stop": self.at(15)})
        self.assertEqual(b.state, "requested")
        self.assertFalse(b.event_id)

    def test_closed_bookings_are_read_only(self):
        b = self.book(self.alice, self.room, 10, 11)
        b.with_user(self.alice).action_cancel()
        with self.assertRaises(UserError):
            b.with_user(self.alice).write({"subject": "Changed"})

    # ------------------------------------------------------------ access rights
    def test_users_only_change_their_own_bookings(self):
        b = self.book(self.alice, self.room, 10, 11)
        self.assertEqual(b.with_user(self.bob).subject, "Test", "everyone can read bookings")
        with self.assertRaises(AccessError):
            b.with_user(self.bob).write({"subject": "Mine now"})
        with self.assertRaises(AccessError):
            b.with_user(self.bob).action_cancel()

    def test_users_cannot_book_for_someone_else(self):
        with self.assertRaises(AccessError):
            self.book(self.alice, self.room, 10, 11, user_id=self.bob.id)

    def test_users_cannot_delete_or_edit_resources(self):
        b = self.book(self.alice, self.room, 10, 11)
        with self.assertRaises(AccessError):
            b.with_user(self.alice).unlink()
        with self.assertRaises(AccessError):
            self.room.with_user(self.alice).write({"capacity": 99})

    def test_cannot_book_in_the_past(self):
        with self.assertRaises(UserError):
            self.env["booking.booking"].with_user(self.alice).create({
                "subject": "Past", "resource_id": self.projector.id,
                "start": fields.Datetime.now() - timedelta(days=3),
                "stop": fields.Datetime.now() - timedelta(days=3, hours=-1)})

    # ------------------------------------------------------------ scheduled job
    def _run_cron_at(self, when):
        with patch.object(fields.Datetime, "now", return_value=when):
            self.env["booking.booking"]._cron_booking_maintenance()

    def test_cron_no_show_complete_expire_remind(self):
        no_show = self.book(self.alice, self.projector, 10, 11)             # confirmed, check-in needed
        attended = self.book(self.bob, self.projector, 11, 12)
        unapproved = self.book(self.alice, self.room, 10, 11)                # stays requested
        attended.with_context(booking_state_change=True).write({"checked_in": True})

        self._run_cron_at(self.at(10, 10))   # within grace: nothing cancelled yet
        self.assertEqual(no_show.state, "confirmed")
        self.assertTrue(attended.reminder_sent, "reminder for the 11:00 booking")
        self.assertEqual(unapproved.state, "cancelled")
        self.assertEqual(unapproved.cancel_reason, "expired")

        self._run_cron_at(self.at(10, 20))   # grace over
        self.assertEqual(no_show.state, "cancelled")
        self.assertEqual(no_show.cancel_reason, "no_show")

        self._run_cron_at(self.at(12, 5))
        self.assertEqual(attended.state, "completed")

    def test_next_free_slot_helper(self):
        self.book(self.alice, self.room, 10, 12)
        probe = self.env["booking.booking"].new({
            "subject": "Probe", "resource_id": self.room.id, "start": self.at(10), "stop": self.at(11)})
        with patch.object(fields.Datetime, "now", return_value=self.at(8)):
            self.assertEqual(probe._next_free_slot(), self.at(12))
