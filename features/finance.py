import re
from datetime import datetime, timedelta
from functools import wraps

from flask import abort, flash, g, redirect, render_template, request, url_for

CONTRIBUTION_CAP = 1_000_000
EXPENSE_CAP = 5_000_000
CONTRIBUTIONS_PER_DAY = 10
MPESA_RE = re.compile(r"[A-Z0-9]{8,12}")


def _escape(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def register(ctx):
    app, db, Member = ctx.app, ctx.db, ctx.Member
    login_required, super_required = ctx.login_required, ctx.super_required
    utcnow, log_action = ctx.utcnow, ctx.log_action

    class Campaign(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        title = db.Column(db.String(120), nullable=False)
        purpose = db.Column(db.String(1000), nullable=False)
        target = db.Column(db.Integer, nullable=False)
        deadline = db.Column(db.Date, nullable=True)
        status = db.Column(db.String(12), nullable=False, default="active")
        created_by = db.Column(db.String(100), nullable=False)
        created_at = db.Column(db.DateTime, default=utcnow)

    class Contribution(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        campaign_id = db.Column(db.Integer, nullable=False, index=True)
        member_id = db.Column(db.Integer, nullable=False, index=True)
        member_name = db.Column(db.String(100), nullable=False)
        amount = db.Column(db.Integer, nullable=False)
        reference = db.Column(db.String(20), nullable=False, index=True)
        paid_on = db.Column(db.Date, nullable=False)
        note = db.Column(db.String(200), nullable=False, default="")
        anonymous = db.Column(db.Boolean, nullable=False, default=False)
        status = db.Column(db.String(12), nullable=False, default="pending")
        review_note = db.Column(db.String(200), nullable=False, default="")
        reviewed_by = db.Column(db.String(100), nullable=False, default="")
        reviewed_at = db.Column(db.DateTime, nullable=True)
        created_at = db.Column(db.DateTime, default=utcnow)

    class Expense(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        campaign_id = db.Column(db.Integer, nullable=False, index=True)
        description = db.Column(db.String(200), nullable=False)
        amount = db.Column(db.Integer, nullable=False)
        reference = db.Column(db.String(40), nullable=False, index=True)
        spent_on = db.Column(db.Date, nullable=False)
        status = db.Column(db.String(12), nullable=False, default="recorded")
        review_note = db.Column(db.String(200), nullable=False, default="")
        recorded_by_id = db.Column(db.Integer, nullable=False)
        recorded_by = db.Column(db.String(100), nullable=False)
        decided_by = db.Column(db.String(100), nullable=False, default="")
        decided_at = db.Column(db.DateTime, nullable=True)
        created_at = db.Column(db.DateTime, default=utcnow)

    class Discrepancy(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        campaign_id = db.Column(db.Integer, nullable=False, index=True)
        kind = db.Column(db.String(12), nullable=False)
        item_id = db.Column(db.Integer, nullable=False, index=True)
        note = db.Column(db.String(300), nullable=False)
        status = db.Column(db.String(10), nullable=False, default="open")
        raised_by_id = db.Column(db.Integer, nullable=False)
        raised_by = db.Column(db.String(100), nullable=False)
        raised_at = db.Column(db.DateTime, default=utcnow)
        resolved_by = db.Column(db.String(100), nullable=False, default="")
        resolution = db.Column(db.String(300), nullable=False, default="")
        resolved_at = db.Column(db.DateTime, nullable=True)

    class FinanceAudit(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        actor_id = db.Column(db.Integer, nullable=False)
        actor_name = db.Column(db.String(100), nullable=False)
        action = db.Column(db.String(60), nullable=False)
        subject = db.Column(db.String(80), nullable=False)
        detail = db.Column(db.String(500), nullable=False, default="")
        created_at = db.Column(db.DateTime, default=utcnow, index=True)

    class FinanceRole(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        member_id = db.Column(db.Integer, nullable=False, index=True)
        role = db.Column(db.String(20), nullable=False)
        __table_args__ = (db.UniqueConstraint("member_id", "role"),)

    with app.app_context():
        db.create_all()
        # Older versions had an Approver and an approval step. Tidy them up:
        # waiting or approved expenses now count as recorded.
        Expense.query.filter(Expense.status.in_(("pending", "approved"))).update(
            {"status": "recorded"}, synchronize_session=False)
        Expense.query.filter(Expense.status == "rejected").update(
            {"status": "voided"}, synchronize_session=False)
        FinanceRole.query.filter_by(role="approver").delete()
        db.session.commit()

    # ---------- helpers ----------

    def today():
        return (utcnow() + timedelta(hours=3)).date()

    @app.template_filter("ksh")
    def ksh(amount):
        return f"KSh {int(amount or 0):,}"

    def is_super(member):
        return member.role == "super_admin"

    def is_treasurer(member):
        return db.session.query(FinanceRole.id).filter_by(
            member_id=member.id, role="treasurer").first() is not None

    def is_staff(member):
        return is_super(member) or is_treasurer(member)

    def treasurer_ids():
        return [r.member_id for r in FinanceRole.query.filter_by(
            role="treasurer").all()]

    def super_ids():
        return [m.id for m in Member.query.with_entities(Member.id).filter_by(
            role="super_admin", status="active").all()]

    def staff_ids():
        return super_ids() + treasurer_ids()

    def can_confirm(member, row):
        return is_staff(member) and member.id != row.member_id

    def audit(action, subject, detail=""):
        db.session.add(FinanceAudit(
            actor_id=g.member.id, actor_name=g.member.name, action=action,
            subject=subject, detail=detail[:500]))

    def tell(ids, title, body, url):
        notify = getattr(ctx, "notify_members", None)
        ids = [i for i in dict.fromkeys(ids) if i != g.member.id]
        if notify and ids:
            notify(ids, "finance", title, body, url)

    def finance_required(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not is_staff(g.member):
                abort(404)
            return view(*args, **kwargs)
        return wrapped

    def parse_amount(text, cap):
        cleaned = re.sub(r"[,\s]", "", text or "").lower()
        if cleaned.startswith("ksh"):
            cleaned = cleaned[3:]
        if not re.fullmatch(r"\d{1,9}", cleaned):
            return None
        value = int(cleaned)
        return value if 1 <= value <= cap else None

    def parse_date(text):
        try:
            return datetime.strptime(text or "", "%Y-%m-%d").date()
        except ValueError:
            return None

    def val(name):
        return request.form.get(name, "").strip()

    def field(name, label, kind="text", value="", **extra):
        item = {"name": name, "label": label, "type": kind, "value": value}
        item.update(extra)
        return item

    def get_campaign(campaign_id):
        row = db.session.get(Campaign, campaign_id)
        if row is None:
            abort(404)
        return row

    def get_contribution(item_id):
        row = db.session.get(Contribution, item_id)
        if row is None:
            abort(404)
        return row

    def get_expense(item_id):
        row = db.session.get(Expense, item_id)
        if row is None:
            abort(404)
        return row

    def is_open(campaign):
        return campaign.status == "active" and (
            campaign.deadline is None or campaign.deadline >= today())

    def open_flags(kind):
        return {d.item_id for d in Discrepancy.query.filter_by(
            kind=kind, status="open").all()}

    def totals(campaign_id):
        bad_c, bad_e = open_flags("contribution"), open_flags("expense")
        out = {"confirmed": 0, "pending": 0, "disputed": 0, "count": 0,
               "spent": 0, "spent_disputed": 0}
        for c in Contribution.query.filter_by(campaign_id=campaign_id).all():
            if c.status == "rejected":
                continue
            if c.id in bad_c:
                out["disputed"] += c.amount
            elif c.status == "confirmed":
                out["confirmed"] += c.amount
                out["count"] += 1
            else:
                out["pending"] += c.amount
        for e in Expense.query.filter_by(campaign_id=campaign_id).all():
            if e.status != "recorded":
                continue
            if e.id in bad_e:
                out["spent_disputed"] += e.amount
            else:
                out["spent"] += e.amount
        out["balance"] = out["confirmed"] - out["spent"]
        return out

    def raise_flag(kind, item_id, campaign_id, note):
        if Discrepancy.query.filter_by(
                kind=kind, item_id=item_id, status="open").first():
            return False
        db.session.add(Discrepancy(
            campaign_id=campaign_id, kind=kind, item_id=item_id, note=note,
            raised_by_id=g.member.id, raised_by=g.member.name))
        audit("Problem flagged", f"{kind} #{item_id}", note)
        tell(staff_ids(), "⚠️ Finance item needs a look",
             "Something was flagged on the finance desk.", "/finance/desk")
        return True

    # ---------- members ----------

    @app.route("/finance")
    @login_required
    def finance():
        campaigns = Campaign.query.order_by(
            Campaign.status.asc(), Campaign.created_at.desc()).all()
        waiting = Contribution.query.filter_by(
            member_id=g.member.id, status="pending").count()
        return render_template(
            "finance.html", data=[(c, totals(c.id)) for c in campaigns],
            pending_mine=waiting, staff=is_staff(g.member))

    @app.route("/finance/campaign/<int:campaign_id>")
    @login_required
    def campaign(campaign_id):
        c = get_campaign(campaign_id)
        bad_c, bad_e = open_flags("contribution"), open_flags("expense")
        confirmed = [r for r in Contribution.query.filter_by(
            campaign_id=c.id, status="confirmed").order_by(
            Contribution.reviewed_at.desc()).all() if r.id not in bad_c]
        names = [r.member_name for r in confirmed if not r.anonymous][:30]
        spending = [e for e in Expense.query.filter_by(
            campaign_id=c.id, status="recorded").order_by(
            Expense.spent_on.desc()).all() if e.id not in bad_e]
        return render_template(
            "campaign.html", c=c, t=totals(c.id), names=names,
            hidden=sum(1 for r in confirmed if r.anonymous),
            spending=spending, open=is_open(c), staff=is_staff(g.member))

    @app.route("/finance/campaign/<int:campaign_id>/contribute",
               methods=["GET", "POST"])
    @login_required
    def contribute(campaign_id):
        c = get_campaign(campaign_id)
        if not is_open(c):
            flash("This campaign is not accepting contributions.")
            return redirect(url_for("campaign", campaign_id=c.id))
        errors = []
        form = {"amount": "", "reference": "", "paid_on": today().isoformat(),
                "note": "", "anonymous": False}
        if request.method == "POST":
            form = {"amount": val("amount"),
                    "reference": val("reference").upper(),
                    "paid_on": val("paid_on"), "note": val("note"),
                    "anonymous": request.form.get("anonymous") == "yes"}
            amount = parse_amount(form["amount"], CONTRIBUTION_CAP)
            paid_on = parse_date(form["paid_on"])
            if amount is None:
                errors.append("Enter an amount from KSh 1 to KSh 1,000,000.")
            if not MPESA_RE.fullmatch(form["reference"]):
                errors.append("Enter the M-Pesa confirmation code "
                              "(8 to 12 letters and numbers).")
            if paid_on is None or paid_on > today() \
                    or paid_on < today() - timedelta(days=90):
                errors.append("Choose the date you paid (within the last 90 days).")
            if len(form["note"]) > 200:
                errors.append("Keep the note under 200 characters.")
            if MPESA_RE.fullmatch(form["reference"]) and \
                    Contribution.query.filter(
                        Contribution.reference == form["reference"],
                        Contribution.status != "rejected").first():
                errors.append("That M-Pesa code has already been submitted.")
            recent = Contribution.query.filter(
                Contribution.member_id == g.member.id,
                Contribution.created_at >= utcnow() - timedelta(hours=24)
            ).count()
            if recent >= CONTRIBUTIONS_PER_DAY:
                errors.append("You can submit up to 10 contributions a day.")
            if not errors:
                row = Contribution(
                    campaign_id=c.id, member_id=g.member.id,
                    member_name=g.member.name, amount=amount,
                    reference=form["reference"], paid_on=paid_on,
                    note=form["note"], anonymous=form["anonymous"])
                db.session.add(row)
                db.session.flush()
                audit("Contribution submitted", f"contribution #{row.id}",
                      f"{ksh(amount)} ref {row.reference} for {c.title}")
                tell(staff_ids(), "🧾 Payment to confirm",
                     "A contribution is waiting to be confirmed.",
                     "/finance/desk")
                db.session.commit()
                flash("Thank you. The Treasurer will check your payment "
                      "against the M-Pesa statement.")
                return redirect(url_for("my_contributions"))
        fields = [
            field("amount", "Amount you sent (KSh)", value=form["amount"],
                  mode="numeric", placeholder="500"),
            field("reference", "M-Pesa confirmation code",
                  value=form["reference"], hint="from your M-Pesa message",
                  placeholder="SGL1A2B3C4"),
            field("paid_on", "Date you paid", "date", form["paid_on"]),
            field("note", "Note", value=form["note"], hint="optional"),
            field("anonymous", "Do not show my name to other members",
                  "checkbox", form["anonymous"]),
        ]
        return render_template(
            "finance_form.html", title="Contribute to " + c.title,
            intro="Send the money by M-Pesa first, then enter the details "
                  "here. It counts once the Treasurer confirms it.",
            fields=fields, errors=errors, button="Submit contribution",
            back=url_for("campaign", campaign_id=c.id))

    @app.route("/finance/mine")
    @login_required
    def my_contributions():
        rows = Contribution.query.filter_by(member_id=g.member.id).order_by(
            Contribution.created_at.desc()).all()
        titles = {c.id: c.title for c in Campaign.query.all()}
        return render_template("my_contributions.html", rows=rows,
                               titles=titles,
                               flagged=open_flags("contribution"))

    @app.route("/finance/contribution/<int:cid>/dispute", methods=["POST"])
    @login_required
    def dispute_contribution(cid):
        row = get_contribution(cid)
        if row.member_id != g.member.id:
            abort(404)
        note = val("note")
        if not 5 <= len(note) <= 300:
            flash("Describe the problem in 5 to 300 characters.")
        elif raise_flag("contribution", row.id, row.campaign_id, note):
            db.session.commit()
            flash("Thank you. The finance team will look into it.")
        else:
            flash("This one is already under review.")
        return redirect(url_for("my_contributions"))

    # ---------- finance desk (Treasurer and Super Admin) ----------

    @app.route("/finance/desk")
    @finance_required
    def finance_desk():
        campaigns = Campaign.query.order_by(Campaign.created_at.desc()).all()
        return render_template(
            "finance_desk.html",
            pending=Contribution.query.filter_by(status="pending").order_by(
                Contribution.created_at.asc()).all(),
            flags=Discrepancy.query.filter_by(status="open").order_by(
                Discrepancy.raised_at.asc()).all(),
            campaigns=campaigns, titles={c.id: c.title for c in campaigns},
            flagged_c=open_flags("contribution"), can_confirm=can_confirm,
            super=is_super(g.member))

    @app.route("/finance/contribution/<int:cid>/confirm", methods=["POST"])
    @finance_required
    def confirm_contribution(cid):
        row = get_contribution(cid)
        if not can_confirm(g.member, row):
            abort(404)
        if row.status != "pending":
            flash("That payment was already handled.")
            return redirect(url_for("finance_desk"))
        row.status, row.review_note = "confirmed", ""
        row.reviewed_by, row.reviewed_at = g.member.name, utcnow()
        audit("Contribution confirmed", f"contribution #{row.id}",
              f"{ksh(row.amount)} ref {row.reference} from {row.member_name}")
        tell([row.member_id], "✅ Contribution confirmed",
             "Thank you. Your contribution was confirmed.", "/finance/mine")
        db.session.commit()
        flash("Confirmed.")
        return redirect(url_for("finance_desk"))

    @app.route("/finance/contribution/<int:cid>/reject", methods=["POST"])
    @finance_required
    def reject_contribution(cid):
        row = get_contribution(cid)
        if not can_confirm(g.member, row):
            abort(404)
        reason = val("reason")
        if row.status != "pending":
            flash("That payment was already handled.")
        elif not 3 <= len(reason) <= 200:
            flash("Give a reason (3 to 200 characters).")
        else:
            row.status, row.review_note = "rejected", reason
            row.reviewed_by, row.reviewed_at = g.member.name, utcnow()
            audit("Contribution rejected", f"contribution #{row.id}",
                  f"ref {row.reference} | reason: {reason}")
            tell([row.member_id], "Contribution needs attention",
                 "Please open your contributions for details.", "/finance/mine")
            db.session.commit()
            flash("Rejected.")
        return redirect(url_for("finance_desk"))

    @app.route("/finance/contribution/<int:cid>/edit", methods=["GET", "POST"])
    @finance_required
    def edit_contribution(cid):
        row = get_contribution(cid)
        if not can_confirm(g.member, row) or row.status == "rejected":
            abort(404)
        errors = []
        form = {"amount": str(row.amount), "reference": row.reference,
                "paid_on": row.paid_on.isoformat(), "reason": ""}
        if request.method == "POST":
            form = {"amount": val("amount"),
                    "reference": val("reference").upper(),
                    "paid_on": val("paid_on"), "reason": val("reason")}
            amount = parse_amount(form["amount"], CONTRIBUTION_CAP)
            paid_on = parse_date(form["paid_on"])
            if amount is None:
                errors.append("Enter an amount from KSh 1 to KSh 1,000,000.")
            if not MPESA_RE.fullmatch(form["reference"]):
                errors.append("The M-Pesa code must be 8 to 12 letters and numbers.")
            if paid_on is None or paid_on > today():
                errors.append("Choose a valid payment date.")
            if not 3 <= len(form["reason"]) <= 200:
                errors.append("Write the reason for this correction.")
            if not errors and form["reference"] != row.reference and \
                    Contribution.query.filter(
                        Contribution.reference == form["reference"],
                        Contribution.status != "rejected",
                        Contribution.id != row.id).first():
                errors.append("That M-Pesa code is already used.")
            changes = []
            if not errors:
                if amount != row.amount:
                    changes.append(f"amount {row.amount} to {amount}")
                if form["reference"] != row.reference:
                    changes.append(
                        f"reference {row.reference} to {form['reference']}")
                if paid_on != row.paid_on:
                    changes.append(f"date {row.paid_on} to {paid_on}")
                if not changes:
                    errors.append("You have not changed anything.")
            if not errors:
                row.amount, row.reference, row.paid_on = \
                    amount, form["reference"], paid_on
                audit("Contribution corrected", f"contribution #{row.id}",
                      "; ".join(changes) + f" | reason: {form['reason']}")
                tell([row.member_id], "A correction was made",
                     "A change was made to one of your contributions.",
                     "/finance/mine")
                db.session.commit()
                flash("Correction saved and recorded in the audit trail.")
                return redirect(url_for("finance_ledger",
                                        campaign_id=row.campaign_id))
        fields = [
            field("amount", "Amount (KSh)", value=form["amount"],
                  mode="numeric"),
            field("reference", "M-Pesa code", value=form["reference"]),
            field("paid_on", "Date paid", "date", form["paid_on"]),
            field("reason", "Reason for the correction", "textarea",
                  form["reason"], max=200),
        ]
        return render_template(
            "finance_form.html", title="Correct a contribution",
            intro=f"From {row.member_name}. The old values are kept in the audit trail.",
            fields=fields, errors=errors, button="Save correction",
            back=url_for("finance_desk"))

    @app.route("/finance/campaign/<int:campaign_id>/ledger")
    @finance_required
    def finance_ledger(campaign_id):
        c = get_campaign(campaign_id)
        return render_template(
            "finance_ledger.html", c=c, t=totals(c.id),
            contributions=Contribution.query.filter_by(
                campaign_id=c.id).order_by(
                Contribution.created_at.desc()).all(),
            expenses=Expense.query.filter_by(campaign_id=c.id).order_by(
                Expense.created_at.desc()).all(),
            flags=Discrepancy.query.filter_by(
                campaign_id=c.id, status="open").all(),
            flagged_c=open_flags("contribution"),
            flagged_e=open_flags("expense"), can_confirm=can_confirm)

    # ---------- expenses ----------

    def expense_fields(form):
        return [
            field("description", "What was it for", value=form["description"],
                  placeholder="Hire of chairs for the meeting"),
            field("amount", "Amount (KSh)", value=form["amount"],
                  mode="numeric"),
            field("reference", "Receipt, invoice or M-Pesa reference",
                  value=form["reference"]),
            field("spent_on", "Date", "date", form["spent_on"]),
        ]

    def check_expense(form, campaign_id, exclude=None):
        errors = []
        amount = parse_amount(form["amount"], EXPENSE_CAP)
        spent_on = parse_date(form["spent_on"])
        if not 3 <= len(form["description"]) <= 200:
            errors.append("Describe the expense (3 to 200 characters).")
        if amount is None:
            errors.append("Enter an amount from KSh 1 to KSh 5,000,000.")
        if not 3 <= len(form["reference"]) <= 40:
            errors.append("Add a receipt, invoice or M-Pesa reference.")
        if spent_on is None or spent_on > today() \
                or spent_on < today() - timedelta(days=365):
            errors.append("Choose a valid date within the last year.")
        if not errors:
            clash = Expense.query.filter(
                Expense.reference == form["reference"],
                Expense.status == "recorded")
            if exclude is not None:
                clash = clash.filter(Expense.id != exclude.id)
            if clash.first():
                errors.append("That reference is already used on another expense.")
            available = totals(campaign_id)["balance"]
            if exclude is not None and exclude.status == "recorded":
                available += exclude.amount
            if amount > available:
                errors.append(
                    f"That is more than the campaign balance ({ksh(available)}).")
        return errors, amount, spent_on

    @app.route("/finance/campaign/<int:campaign_id>/expense/new",
               methods=["GET", "POST"])
    @finance_required
    def new_expense(campaign_id):
        c = get_campaign(campaign_id)
        errors = []
        form = {"description": "", "amount": "", "reference": "",
                "spent_on": today().isoformat()}
        if request.method == "POST":
            form = {k: val(k) for k in form}
            errors, amount, spent_on = check_expense(form, c.id)
            if not errors:
                row = Expense(
                    campaign_id=c.id, description=form["description"],
                    amount=amount, reference=form["reference"],
                    spent_on=spent_on, recorded_by_id=g.member.id,
                    recorded_by=g.member.name)
                db.session.add(row)
                db.session.flush()
                audit("Expense recorded", f"expense #{row.id}",
                      f"{ksh(amount)} ref {row.reference}: {row.description}")
                tell(staff_ids(), "🧾 Expense recorded",
                     "An expense was recorded.", "/finance/desk")
                db.session.commit()
                flash("Expense recorded.")
                return redirect(url_for("finance_ledger", campaign_id=c.id))
        return render_template(
            "finance_form.html", title="Record an expense",
            intro=f"It counts straight away and cannot be more than the "
                  f"balance ({ksh(totals(c.id)['balance'])}).",
            fields=expense_fields(form), errors=errors,
            button="Record expense",
            back=url_for("finance_ledger", campaign_id=c.id))

    @app.route("/finance/expense/<int:eid>/edit", methods=["GET", "POST"])
    @finance_required
    def edit_expense(eid):
        row = get_expense(eid)
        if row.status != "recorded":
            abort(404)
        errors = []
        form = {"description": row.description, "amount": str(row.amount),
                "reference": row.reference,
                "spent_on": row.spent_on.isoformat(), "reason": ""}
        if request.method == "POST":
            form = {k: val(k) for k in form}
            errors, amount, spent_on = check_expense(
                form, row.campaign_id, exclude=row)
            if not 3 <= len(form["reason"]) <= 200:
                errors.append("Write the reason for this correction.")
            changes = []
            if not errors:
                if form["description"] != row.description:
                    changes.append(f"description '{row.description}' to "
                                   f"'{form['description']}'")
                if amount != row.amount:
                    changes.append(f"amount {row.amount} to {amount}")
                if form["reference"] != row.reference:
                    changes.append(
                        f"reference {row.reference} to {form['reference']}")
                if spent_on != row.spent_on:
                    changes.append(f"date {row.spent_on} to {spent_on}")
                if not changes:
                    errors.append("You have not changed anything.")
            if not errors:
                row.description, row.amount = form["description"], amount
                row.reference, row.spent_on = form["reference"], spent_on
                audit("Expense corrected", f"expense #{row.id}",
                      "; ".join(changes) + f" | reason: {form['reason']}")
                tell(staff_ids(), "🧾 Expense corrected",
                     "An expense was corrected.", "/finance/desk")
                db.session.commit()
                flash("Correction saved and recorded in the audit trail.")
                return redirect(url_for("finance_ledger",
                                        campaign_id=row.campaign_id))
        fields = expense_fields(form) + [
            field("reason", "Reason for the correction", "textarea",
                  form["reason"], max=200)]
        return render_template(
            "finance_form.html", title="Correct an expense",
            intro="The old values stay in the audit trail.",
            fields=fields, errors=errors, button="Save correction",
            back=url_for("finance_ledger", campaign_id=row.campaign_id))

    @app.route("/finance/expense/<int:eid>/void", methods=["POST"])
    @finance_required
    def void_expense(eid):
        row = get_expense(eid)
        reason = val("reason")
        if row.status != "recorded":
            flash("That expense is already voided.")
        elif not 3 <= len(reason) <= 200:
            flash("Give a reason (3 to 200 characters).")
        else:
            row.status, row.review_note = "voided", reason
            row.decided_by, row.decided_at = g.member.name, utcnow()
            audit("Expense voided", f"expense #{row.id}",
                  f"ref {row.reference} | reason: {reason}")
            tell(staff_ids(), "Expense voided", "An expense was voided.",
                 "/finance/desk")
            db.session.commit()
            flash("Voided. It no longer counts.")
        return redirect(url_for("finance_ledger",
                                campaign_id=row.campaign_id))

    # ---------- discrepancies and audit ----------

    @app.route("/finance/flag/<kind>/<int:item_id>", methods=["GET", "POST"])
    @finance_required
    def flag_item(kind, item_id):
        if kind == "contribution":
            row = get_contribution(item_id)
        elif kind == "expense":
            row = get_expense(item_id)
        else:
            abort(404)
        errors, note = [], ""
        if request.method == "POST":
            note = val("note")
            if not 3 <= len(note) <= 300:
                errors.append("Describe the problem (3 to 300 characters).")
            else:
                if raise_flag(kind, row.id, row.campaign_id, note):
                    db.session.commit()
                    flash("Flagged. It now counts as disputed until resolved.")
                else:
                    flash("This item is already flagged.")
                return redirect(url_for("finance_ledger",
                                        campaign_id=row.campaign_id))
        return render_template(
            "finance_form.html", title="Flag a problem",
            intro=f"This {kind} will count as disputed until it is resolved.",
            fields=[field("note", "What looks wrong", "textarea", note,
                          max=300)],
            errors=errors, button="Flag it",
            back=url_for("finance_ledger", campaign_id=row.campaign_id))

    @app.route("/finance/discrepancy/<int:did>/resolve",
               methods=["GET", "POST"])
    @finance_required
    def resolve_flag(did):
        d = db.session.get(Discrepancy, did)
        if d is None or d.status != "open":
            abort(404)
        if d.raised_by_id == g.member.id and not is_super(g.member):
            abort(404)  # someone else resolves it, unless you are the Super Admin
        errors, text = [], ""
        if request.method == "POST":
            text = val("resolution")
            if not 3 <= len(text) <= 300:
                errors.append("Explain how it was resolved (3 to 300 characters).")
            else:
                d.status, d.resolved_by = "resolved", g.member.name
                d.resolution, d.resolved_at = text, utcnow()
                audit("Problem resolved", f"{d.kind} #{d.item_id}", text)
                db.session.commit()
                flash("Resolved.")
                return redirect(url_for("finance_desk"))
        return render_template(
            "finance_form.html", title="Resolve a problem",
            intro=f"Flagged by {d.raised_by}: {d.note}",
            fields=[field("resolution", "How was it resolved", "textarea",
                          text, max=300)],
            errors=errors, button="Mark as resolved",
            back=url_for("finance_desk"))

    @app.route("/finance/audit")
    @finance_required
    def finance_audit():
        rows = FinanceAudit.query.order_by(
            FinanceAudit.created_at.desc()).limit(300).all()
        return render_template("finance_audit.html", rows=rows)

    # ---------- campaigns (Treasurer and Super Admin) ----------

    @app.route("/finance/campaign/new", methods=["GET", "POST"])
    @finance_required
    def new_campaign():
        errors = []
        form = {"title": "", "purpose": "", "target": "", "deadline": ""}
        if request.method == "POST":
            form = {k: val(k) for k in form}
            target = parse_amount(form["target"], 100_000_000)
            deadline = parse_date(form["deadline"]) if form["deadline"] else None
            if not 3 <= len(form["title"]) <= 120:
                errors.append("Give the campaign a title (3 to 120 characters).")
            if not 10 <= len(form["purpose"]) <= 1000:
                errors.append("Explain the purpose (10 to 1000 characters).")
            if target is None:
                errors.append("Enter a target amount in KSh.")
            if form["deadline"] and (deadline is None or deadline < today()):
                errors.append("The deadline must be a date from today onwards.")
            if not errors:
                row = Campaign(title=form["title"], purpose=form["purpose"],
                               target=target, deadline=deadline,
                               created_by=g.member.name)
                db.session.add(row)
                db.session.flush()
                audit("Campaign created", f"campaign #{row.id}",
                      f"{row.title}, target {ksh(target)}")
                everyone = [m.id for m in Member.query.with_entities(
                    Member.id).filter_by(status="active").all()]
                tell(everyone, "💚 New campaign: " + row.title,
                     "Tap to see how you can help.",
                     f"/finance/campaign/{row.id}")
                db.session.commit()
                flash("Campaign created.")
                return redirect(url_for("campaign", campaign_id=row.id))
        fields = [
            field("title", "Title", value=form["title"]),
            field("purpose", "What is the money for", "textarea",
                  form["purpose"], max=1000),
            field("target", "Target (KSh)", value=form["target"],
                  mode="numeric"),
            field("deadline", "Deadline", "date", form["deadline"],
                  hint="optional"),
        ]
        return render_template(
            "finance_form.html", title="New campaign",
            intro="Every member will be told about it.", fields=fields,
            errors=errors, button="Create campaign", back=url_for("finance"))

    @app.route("/finance/campaign/<int:campaign_id>/status", methods=["POST"])
    @finance_required
    def campaign_status(campaign_id):
        c = get_campaign(campaign_id)
        action = val("action")
        if action in ("close", "reopen"):
            c.status = "closed" if action == "close" else "active"
            audit("Campaign " + ("closed" if action == "close" else "reopened"),
                  f"campaign #{c.id}", c.title)
            db.session.commit()
            flash("Campaign closed." if action == "close"
                  else "Campaign reopened.")
        return redirect(url_for("campaign", campaign_id=c.id))

    # ---------- the Treasurer role (Super Admin only) ----------

    @app.route("/admin/finance-roles")
    @super_required
    def finance_roles():
        q = request.args.get("q", "").strip()[:60]
        names = {m.id: m.name for m in Member.query.filter_by(
            status="active").all()}
        holders = [(r.member_id, names[r.member_id])
                   for r in FinanceRole.query.filter_by(role="treasurer").all()
                   if r.member_id in names]
        results = []
        if q:
            results = Member.query.filter(
                Member.status == "active",
                Member.name.ilike(f"%{_escape(q)}%", escape="\\")
            ).order_by(Member.name).limit(20).all()
        return render_template("finance_roles.html", holders=holders, q=q,
                               results=results)

    @app.route("/admin/finance-roles/<int:member_id>", methods=["POST"])
    @super_required
    def set_finance_role(member_id):
        target = db.session.get(Member, member_id)
        action = val("action")
        if target is None or target.status != "active" \
                or action not in ("give", "remove"):
            abort(404)
        existing = FinanceRole.query.filter_by(role="treasurer").all()
        mine = next((r for r in existing if r.member_id == target.id), None)
        if action == "give":
            if mine:
                flash(f"{target.name} is already the Treasurer.")
            elif existing:
                flash("There is already a Treasurer. Remove them first.")
            else:
                db.session.add(FinanceRole(member_id=target.id,
                                           role="treasurer"))
                audit("Treasurer appointed", target.name)
                log_action("Made Treasurer", target.name)
                db.session.commit()
                flash(f"{target.name} is now the Treasurer.")
        elif mine:
            db.session.delete(mine)
            audit("Treasurer removed", target.name)
            log_action("Removed Treasurer role", target.name)
            db.session.commit()
            flash(f"{target.name} is no longer the Treasurer.")
        return redirect(url_for("finance_roles"))