"""Reversible specimen documents, not statements or product data."""

from tests.c08_02.domain import seal


def projects(overhead="separate"):
    result = {}
    for p in ("R", "S"):
        first = p == "R"
        binding = dict(
            company="LAB",
            project=p,
            contract="OWN-" + p,
            owner="client-" + p,
            currency="EGP",
            revision=1,
            cut="2026-12-31",
        )
        docs = {}

        def issue(ref, issuer, day, **facts):
            d = dict(
                binding=binding,
                ref=p + "/" + ref,
                issuer=issuer,
                version=1,
                day=f"2026-12-{day:02}",
                facts=facts,
            )
            docs[ref] = dict(d, stamp=seal(d))

        issue(
            "terms",
            "contract",
            1,
            unit="m2",
            rate=1000 if first else 600,
            quantity=100 if first else 60,
            status="ACTIVE",
            control="over-time",
        )
        issue(
            "earned",
            "engineer",
            18,
            accepted=80 if first else 40,
            recognition="approved",
            rule="terms",
        )
        mode = overhead if first else "none"
        origin = p + "/HQ-next"
        amount = 0 if mode == "none" else 2000
        included = amount if mode == "included" else 0
        direct = 6000 if first else 4000
        issue(
            "estimate",
            "control",
            18,
            approved=True,
            remaining=20,
            commitment=8000 if first else 2000,
            direct=direct,
            uncommitted=direct + included,
            overhead_slice=dict(source=origin, amount=included) if included else None,
            includes_commitment=True,
        )
        issue(
            "cost",
            "accountant",
            18,
            wages=16000 if first else 5000,
            plant=9000 if first else 5000,
            shared=2000 if first else 1000,
            unassigned=1000,
            material_source="issues",
            unresolved=False,
        )
        issue(
            "general",
            "director",
            31,
            source="HQ-12",
            prepared="cost-controller",
            approved="director",
            pool=9000,
            weight=4 if first else 5,
            denominator=9,
            allocation_basis="ساعات الدعم المعتمدة",
            coverage="through-cut",
            through=binding["cut"],
        )
        issue(
            "future_general",
            "director",
            31,
            source=origin,
            approved="director",
            after=binding["cut"],
            through="completion",
            estimate=docs["estimate"]["stamp"],
            coverage=mode,
            amount=amount if mode != "unknown" else None,
        )
        issue(
            "owner",
            "controller",
            18,
            consumed=4000 if first else 0,
            direct_paid=5000 if first else 0,
            eligible=3500 if first else 0,
            classification="agency" if first else "company-only",
            proof="owner-statement-" + p,
        )
        issue(
            "rules",
            "director",
            1,
            stale_days=30,
            max_lag=2,
            min_cash=12500,
            cost_ceiling=29000,
            version=1,
        )
        issue(
            "plan",
            "engineer",
            18,
            planned=90 if first else 42,
            lag=3 if first else 1,
            baseline="PL-" + p,
            reason="تأخر التوريد",
        )
        issue("budget", "estimator", 1, material="أسمنت", unit="كيس", qty=35, price=90)
        issue(
            "supply",
            "buyer",
            5,
            material="أسمنت",
            unit="كيس",
            vendor="V1" if first else "V2",
            ordered=80,
            delivered=60,
            on_time=50 if first else 55,
            price=100,
            benchmark=110,
            comparison="supplier-offer-" + p,
            invoice_qty=60,
            due="2026-12-25",
        )
        issue(
            "pieces",
            "store",
            1,
            serial="SN-" + p,
            received="2026-10-15",
            value=270,
            last_move="2026-10-15",
        )
        issue("pool", "store", 1, opening=20, value=2000, method="MWA")
        issue(
            "sub",
            "engineer",
            18,
            contractor="K1" if first else "K2",
            submitted=50,
            accepted=45 if first else 42,
            retention=205,
            advance=200,
            net=3545,
            paid=1000,
            due="2026-12-28",
        )
        for i, (day, qty, item, vendor) in enumerate(
            [
                (10, 10, "STD-01", "V1" if first else "V2"),
                (11, 15, "STD-02", None),
                (12, 5, "STD-01", None),
            ]
        ):
            issue(
                "use" + str(i),
                "store",
                day,
                scope="ZONE-1" if i != 1 else "ZONE-2",
                item=item,
                material="أسمنت",
                unit="كيس",
                quantity=qty,
                contractor="K1" if first else "K2",
                vendor=vendor,
                assignment="sub",
                allocation="supply" if vendor else None,
            )
        account = dict(
            company="LAB", project=p, bank="bank", id="ACC-" + p, currency="EGP"
        )
        issue(
            "opening",
            "treasurer",
            1,
            account=account,
            balance=10000 if first else 20000,
        )
        for name, sign, gross, settled, target in [
            ("in", 1, 10000, 4000, "2027-01-02"),
            ("out", -1, 6000, 2000, "2027-01-05"),
        ]:
            issue(
                name,
                "treasury-plan",
                6,
                account=account,
                direction=sign,
                amount=gross,
                expected=target,
                origin="supply" if sign == -1 else "scheduled-installment-" + p,
            )
            issue(
                name + "-paid",
                "bank-confirmation",
                10 if sign == 1 else 17,
                account=account,
                applied=name,
                amount=settled,
                reference="bank-" + p + name,
            )
        result[p] = dict(binding=binding, docs=docs)
    return result


def revised(prior):
    from copy import deepcopy

    packet = deepcopy(prior)
    packet["previous"] = seal(prior)
    record = packet["docs"]["cost"]
    record["version"] = 2
    record["correction"] = dict(
        prior=record.pop("stamp"), reason="تصحيح ساعات عمل مؤيد", approval="director-2"
    )
    record["facts"]["wages"] += 1000
    record["stamp"] = seal(record)
    return packet
