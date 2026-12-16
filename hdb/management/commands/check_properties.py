"""
check_properties -- audit every stored property value against the catalog.

The database enforces what it can (unique keys, "only the column that matches
the value type is filled", unit/limit shape of a definition). The rest --
values within their limits and options, an instance value belonging to its
own component, no override of a fixed property, uploaded files still on disk
-- is enforced in code at every write, so this command re-checks all of it
for data that got in some other way (a restore, a script that bypassed
hdb.properties, a hand edit in SQL) or that predates a rule.

Read-only. Exit status is non-zero if anything is wrong, so it can run in
cron or CI:

    python manage.py check_properties
"""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from hdb.models import ComponentProperty, DesignProperty, InstanceValue, PropertyDef


class Command(BaseCommand):
    help = "Check every stored property value against its catalog definition (read-only)."

    def handle(self, *args, **options):
        problems = []

        def report(what, message):
            problems.append(f"{what}: {message}")

        def check_value(row, what):
            d = row.definition()
            if row.value_type != d.value_type:
                report(what, f"stored as {row.value_type!r} but {d.name!r} is {d.value_type!r}")
                return
            try:
                row._check_value()
            except ValidationError as exc:
                report(what, "; ".join(exc.messages))
            if d.value_type == "file" and row.value_file:
                try:
                    if not row.value_file.storage.exists(row.value_file.name):
                        report(what, f"file {row.value_file.name!r} is missing from storage")
                except Exception as exc:   # an unreachable storage backend
                    report(what, f"cannot check file {row.value_file.name!r}: {exc}")

        n_defs = n_cp = n_iv = n_dp = 0

        for d in PropertyDef.objects.select_related("unit"):
            n_defs += 1
            try:
                d.clean()
            except ValidationError as exc:
                report(f"definition {d.name!r}", "; ".join(exc.messages))

        for cp in ComponentProperty.objects.select_related("component", "property_def__unit"):
            n_cp += 1
            what = f"component {cp.component.name!r} / {cp.property_def.name!r}"
            check_value(cp, what)
            if cp.fixed and not cp.has_value():
                report(what, "fixed but has no value")
            if cp.fixed and cp.instance_values.exists():
                report(what, f"fixed but {cp.instance_values.count()} instance(s) override it")

        for iv in InstanceValue.objects.select_related(
                "instance", "component_property__component", "component_property__property_def__unit"):
            n_iv += 1
            cp = iv.component_property
            what = f"instance {iv.instance} / {cp.property_def.name!r}"
            check_value(iv, what)
            if iv.instance.component_id != cp.component_id:
                report(what, f"belongs to component {cp.component.name!r}, not the instance's own component")
            if cp.fixed:
                report(what, "overrides a fixed property")

        for dp in DesignProperty.objects.select_related("design", "property_def__unit"):
            n_dp += 1
            what = f"design {dp.design.name!r} / {dp.property_def.name!r}"
            check_value(dp, what)

        self.stdout.write(
            f"Checked {n_defs} definition(s), {n_cp} component propert(ies), "
            f"{n_iv} instance value(s), {n_dp} design propert(ies).")
        if problems:
            for line in problems:
                self.stderr.write(f"  PROBLEM  {line}")
            raise CommandError(f"{len(problems)} problem(s) found.")
        self.stdout.write(self.style.SUCCESS("All property values are consistent."))
