import frappe
from frappe import _, scrub
from frappe.utils import cint, flt
from six import iteritems

from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport
from itertools import groupby


def execute(filters=None):
    args = {
        "party_type": "Customer",
        "naming_by": ["Selling Settings", "cust_master_name"],
    }
    return AccountReceivableSummary(filters).run(args)


class AccountReceivableSummary(ReceivablePayableReport):
    def run(self, args):
        self.party_type = args.get("party_type")
        self.party_naming_by = frappe.db.get_value(
            args.get("naming_by")[0], None, args.get("naming_by")[1]
        )
        self.get_columns()
        self.get_data(args)
        result = []
        if self.filters.based_by == "Debtor":
            sorted_data = sorted(self.data, key=lambda x: x["customer_group"])
            grouped_data = groupby(sorted_data, key=lambda x: x["customer_group"])
            result = [
                {
                    "customer_group": key,
                    "receipt": f"""<button style='padding: 3px; margin:-5px' class='btn btn-primary' onClick='receipt("","", "{key}")'>Receipt</button>""",
                    "outstanding": sum(item["outstanding"] for item in group),
                }
                for key, group in grouped_data
            ]
        else:
            result = self.data
        return self.columns, result

    # ------------------------------------------------------------------
    #  DATA  EXTRACTION
    # ------------------------------------------------------------------
    def get_data(self, args):
        self.data = []

        # base report data
        self.receivables = ReceivablePayableReport(self.filters).run(args)[1]
        self.get_party_total(args)

        # batch prefetches
        responsible_map = frappe._dict(
            {
                r.parent: r.responsible
                for r in frappe.get_all(
                    "Customer Credit Limit", fields=["parent", "responsible"]
                )
            }
        )
        patient_info_map = frappe._dict(
            {
                r.customer: {"mobile_no": r.mobile_no, "name": r.name}
                for r in frappe.get_all(
                    "Patient", fields=["customer", "mobile_no", "name"]
                )
            }
        )
        party_name_map = (
            frappe._dict(
                {
                    r.name: r.customer_name
                    for r in frappe.get_all(
                        "Customer", fields=["name", "customer_name"]
                    )
                }
            )
            if self.party_naming_by == "Naming Series"
            else frappe._dict()
        )

        # advances & GL – use custom helper (no PyPika / Query Builder)
        party_advance_amount = get_partywise_advanced_payment_amount_custom(
            self.party_type,
            self.filters.report_date,
            self.filters.show_future_payments,
            self.filters.company,
        ) or {}

        gl_balance_map = (
            get_gl_balance(self.filters.report_date)
            if self.filters.show_gl_balance
            else {}
        )

        # build rows
        for party, party_dict in iteritems(self.party_total):
            if round(party_dict.outstanding, 10) == 0:
                continue

            row = frappe._dict()
            row.party = party
            if self.party_naming_by == "Naming Series":
                row.party_name = party_name_map.get(party)

            row.resonsible = responsible_map.get(party)
            row.mobile_no = patient_info_map.get(party, {}).get("mobile_no")
            row.patient = patient_info_map.get(party, {}).get("name")

            row.receipt = f"""<button style='padding: 3px; margin:-5px' class='btn btn-primary' onClick='receipt("{party}", "{party_dict.outstanding}")'>Receipt</button>"""
            row.statement = f"""<button style='padding: 3px; margin:-5px' class='btn btn-primary' onClick='statement("{party}")'>Statements</button>"""

            row.update(party_dict)
            row.advance = party_advance_amount.get(party, 0)

            if self.filters.show_gl_balance:
                row.gl_balance = gl_balance_map.get(party)
                row.diff = flt(row.outstanding) - flt(row.gl_balance)

            self.data.append(row)

    # ------------------------------------------------------------------
    #  PARTY TOTALS
    # ------------------------------------------------------------------
    def get_party_total(self, args):
        self.party_total = frappe._dict()
        for d in self.receivables:
            self.init_party_total(d)
            for k in list(self.party_total[d.party]):
                if k not in ["currency", "sales_person"]:
                    self.party_total[d.party][k] += flt(d.get(k, 0.0))
            self.set_party_details(d)

    def init_party_total(self, row):
        self.party_total.setdefault(
            row.party,
            frappe._dict(
                {
                    "invoiced": 0.0,
                    "paid": 0.0,
                    "credit_note": 0.0,
                    "outstanding": 0.0,
                    "range1": 0.0,
                    "range2": 0.0,
                    "range3": 0.0,
                    "range4": 0.0,
                    "range5": 0.0,
                    "total_due": 0.0,
                    "sales_person": [],
                }
            ),
        )

    def set_party_details(self, row):
        self.party_total[row.party].currency = row.currency
        for key in ("territory", "customer_group", "supplier_group"):
            if row.get(key):
                self.party_total[row.party][key] = row.get(key)
        if row.sales_person:
            self.party_total[row.party].sales_person.append(row.sales_person)

    # ------------------------------------------------------------------
    #  COLUMNS
    # ------------------------------------------------------------------
    def get_columns(self):
        self.columns = []
        self.add_column(
            label=_("Customer ID"),
            fieldname="party",
            fieldtype="Link",
            options=self.party_type,
            width=180,
        )
        if self.party_naming_by == "Naming Series":
            self.add_column(
                _("{0} Name").format(self.party_type),
                fieldname="party_name",
                fieldtype="Data",
                width=200,
            )
        self.add_column(_("Patient ID"), fieldname="patient", fieldtype="Data")
        self.add_column(_("Mobile No"), fieldname="mobile_no", fieldtype="Data")
        self.add_column(
            label=_("Customer Group"),
            fieldname="customer_group",
            fieldtype="Link",
            options="Customer Group",
            width=150,
        )
        self.add_column(_("Responsible"), fieldname="resonsible", fieldtype="Data")

        self.add_column(_("Balance"), fieldname="outstanding")
        self.add_column(_("Receipt"), fieldname="receipt", fieldtype="Data")
        self.add_column(_("Print Statement"), fieldname="statement", fieldtype="Data")

        if self.filters.show_gl_balance:
            self.add_column(_("GL Balance"), fieldname="gl_balance")
            self.add_column(_("Difference"), fieldname="diff")

        if self.party_type == "Customer":
            if self.filters.show_sales_person:
                self.add_column(
                    label=_("Sales Person"),
                    fieldname="sales_person",
                    fieldtype="Data",
                )
        else:
            self.add_column(
                label=_("Supplier Group"),
                fieldname="supplier_group",
                fieldtype="Link",
                options="Supplier Group",
            )

        # ageing columns
        self.setup_ageing_columns()

    # ------------------------------------------------------------------
    #  AGEING COLUMNS  –  FIXED
    # ------------------------------------------------------------------
    def setup_ageing_columns(self):
        # ensure all range keys exist and are int
        for k in ("range1", "range2", "range3", "range4"):
            self.filters.setdefault(
                k,
                30 if k == "range1" else 60 if k == "range2" else 90 if k == "range3" else 120,
            )
            self.filters[k] = cint(self.filters[k])

        for i, label in enumerate(
            [
                "0-{range1}".format(range1=self.filters["range1"]),
                "{range1}-{range2}".format(
                    range1=cint(self.filters["range1"]) + 1,
                    range2=self.filters["range2"],
                ),
                "{range2}-{range3}".format(
                    range2=cint(self.filters["range2"]) + 1,
                    range3=self.filters["range3"],
                ),
                "{range3}-{range4}".format(
                    range3=cint(self.filters["range3"]) + 1,
                    range4=self.filters["range4"],
                ),
                "{range4}-{above}".format(
                    range4=cint(self.filters["range4"]) + 1,
                    above=_("Above"),
                ),
            ]
        ):
            self.add_column(label=label, fieldname="range" + str(i + 1))

        self.add_column(label="Total Amount Due", fieldname="total_due")


# ------------------------------------------------------------------
#  HELPER – CUSTOM ADVANCE CALCULATION (NO PYPiKA)
# ------------------------------------------------------------------
def get_partywise_advanced_payment_amount_custom(
    party_type, report_date, show_future_payments, company
):
    """
    Replacement for erpnext.accounts.party.get_partywise_advanced_payment_amount
    using plain SQL to avoid Query Builder / PyPika issues.

    Returns a frappe._dict({party: amount, ...})
    where amount = SUM(debit - credit) for advance GL entries.
    """

    date_cond = ""
    params = [company, party_type]

    if report_date:
        if show_future_payments:
            # Future payments after the report date
            date_cond = "AND posting_date > %s"
        else:
            # Advances up to and including the report date
            date_cond = "AND posting_date <= %s"
        params.append(report_date)

    rows = frappe.db.sql(
        f"""
        SELECT party, SUM(debit - credit) AS amount
        FROM `tabGL Entry`
        WHERE company = %s
          AND party_type = %s
          AND is_cancelled = 0
          AND is_advance = 'Yes'
          {date_cond}
        GROUP BY party
        """,
        params,
        as_dict=True,
    )

    return frappe._dict({d.party: d.amount for d in rows})


# ------------------------------------------------------------------
#  HELPER – GL BALANCE
# ------------------------------------------------------------------
def get_gl_balance(report_date):
    return frappe._dict(
        frappe.db.get_all(
            "GL Entry",
            fields=["party", "sum(debit - credit)"],
            filters={"posting_date": ("<=", report_date), "is_cancelled": 0},
            group_by="party",
            as_list=1,
        )
    )
