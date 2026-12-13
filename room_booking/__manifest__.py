{
    "name": "Room & Equipment Booking",
    "version": "17.0.1.0.0",
    "summary": "Book meeting rooms and equipment by time slot, without double bookings",
    "description": """
Internal users book a resource (room, equipment) for a time slot.

* Overlapping bookings of the same resource are refused, with the next free
  slot and free alternatives suggested in the message
* Each resource has opening hours (in its own timezone)
* Lifecycle Requested -> Confirmed -> Completed / Cancelled, enforced by the system
* Approval by a manager (optional per resource), with a to-do activity for the approver
* Confirmed bookings appear in the Odoo Calendar for organiser and attendees
* Chatter and activities on every booking
* Scheduled job: reminders, no-show cancellation, auto-complete, expiry of
  bookings not approved in time
""",
    "author": "Dilshan Gulati",
    "website": "https://dilshangulati.pages.dev",
    "category": "Productivity",
    "license": "LGPL-3",
    "depends": ["mail", "calendar"],
    "data": [
        "security/booking_security.xml",
        "security/ir.model.access.csv",
        "data/booking_data.xml",
        "views/booking_resource_views.xml",
        "views/booking_booking_views.xml",
        "views/booking_menus.xml",
    ],
    "demo": [
        "demo/booking_demo.xml",
    ],
    "application": True,
    "installable": True,
}
