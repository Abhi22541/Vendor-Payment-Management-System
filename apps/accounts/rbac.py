"""
Permission catalog and default roles.

Synced to the DB after every migrate (signals.py). Default roles are only
seeded once; after that admins manage role permissions through the API.
"""

# module code -> (module label, {activity code: activity label})
PERMISSION_CATALOG: dict[str, tuple[str, dict[str, str]]] = {
    "users": (
        "User Management",
        {
            "view": "View users",
            "create": "Create users",
            "update": "Update users / assign roles",
            "delete": "Deactivate users",
        },
    ),
    "roles": (
        "Role & Permission Management",
        {
            "view": "View roles and permissions",
            "create": "Create roles",
            "update": "Update roles / assign permissions",
            "delete": "Delete roles",
        },
    ),
    "vendors": (
        "Vendor Management",
        {
            "view": "View vendors",
            "create": "Create vendors",
            "update": "Update vendors",
            "delete": "Delete vendors",
            "activate": "Activate / deactivate vendors",
        },
    ),
    "payments": (
        "Payment Requests",
        {
            "view": "View own payment requests",
            "view_all": "View all payment requests",
            "create": "Create payment requests",
            "update": "Edit draft payment requests / documents",
            "submit": "Submit payment requests for approval",
            "cancel": "Cancel draft payment requests",
            "process": "Start processing approved payments",
            "pay": "Mark payments as paid",
        },
    ),
    "approvals": (
        "Approvals",
        {
            "approve": "Approve payment requests",
            "reject": "Reject payment requests",
        },
    ),
    "reports": (
        "Dashboard & Reports",
        {
            "view": "View organisation-wide reports",
            "export": "Export reports",
        },
    ),
    "audit": (
        "Audit Logs",
        {
            "view": "View audit logs and user activity",
        },
    ),
    "notifications": (
        "Notifications",
        {
            "manage": "View email delivery log and retry failed deliveries",
        },
    ),
}


class RoleCode:
    ADMIN = "ADMIN"
    EMPLOYEE = "EMPLOYEE"
    MANAGER = "MANAGER"
    FINANCE = "FINANCE"


DEFAULT_ROLES: dict[str, dict] = {
    RoleCode.ADMIN: {
        "name": "Admin",
        "description": "Manages users, roles and permissions. Has every permission.",
        "permissions": "__all__",
    },
    RoleCode.EMPLOYEE: {
        "name": "Employee",
        "description": "Creates and submits payment requests.",
        "permissions": [
            "vendors.view",
            "payments.view",
            "payments.create",
            "payments.update",
            "payments.submit",
            "payments.cancel",
        ],
    },
    RoleCode.MANAGER: {
        "name": "Manager",
        "description": "Reviews, approves or rejects payment requests.",
        "permissions": [
            "vendors.view",
            "payments.view",
            "payments.view_all",
            "payments.create",
            "payments.update",
            "payments.submit",
            "payments.cancel",
            "approvals.approve",
            "approvals.reject",
            "reports.view",
            "reports.export",
        ],
    },
    RoleCode.FINANCE: {
        "name": "Finance Team",
        "description": "Processes approved payments and updates payment status.",
        "permissions": [
            "vendors.view",
            "vendors.create",
            "vendors.update",
            "vendors.activate",
            "payments.view",
            "payments.view_all",
            "payments.process",
            "payments.pay",
            "reports.view",
            "reports.export",
        ],
    },
}

DEFAULT_SIGNUP_ROLE = RoleCode.EMPLOYEE
