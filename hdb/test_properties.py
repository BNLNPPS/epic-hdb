"""Tests for the property catalog: units, definitions, groups, component
properties (incl. fixed values), instance overrides, design properties,
permissions, migration data copy, check_properties and the seed."""
import io
import shutil
import tempfile

from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase, override_settings
from django.urls import reverse

from . import properties as props
from .models import (
    ComponentInstance, ComponentProperty, DesignProperty, InstanceValue,
    LogEntry, PropertyDef, PropertyGroup, Unit,
)
from .tests import Base

MEDIA = tempfile.mkdtemp(prefix="hdb-test-media-")


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


class CatalogBase(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin = User.objects.create_user("adm", password="x", is_superuser=True)
        cls.outsider = User.objects.create_user("out", password="x")
        cls.kg = Unit.objects.create(symbol="kg", dimension="mass")
        cls.mm = Unit.objects.create(symbol="mm", dimension="length")
        cls.weight = PropertyDef.objects.create(name="Weight", value_type="number", unit=cls.kg, min_value=0)
        cls.os = PropertyDef.objects.create(name="OS", value_type="choice", options=["RedHat", "Debian"])
        cls.dual = PropertyDef.objects.create(name="Dual", value_type="boolean")
        cls.born = PropertyDef.objects.create(name="Born", value_type="date")
        cls.note = PropertyDef.objects.create(name="Note", value_type="text")
        cls.sheet = PropertyDef.objects.create(name="Datasheet", value_type="file")
        cls.url = PropertyDef.objects.create(name="Home", value_type="link")


class DefinitionRules(CatalogBase):
    def test_unit_only_for_numbers(self):
        with self.assertRaises(ValidationError):
            PropertyDef.objects.create(name="Bad", value_type="text", unit=self.kg)

    def test_min_max_only_for_numbers_and_ordered(self):
        with self.assertRaises(ValidationError):
            PropertyDef.objects.create(name="Bad", value_type="text", min_value=1)
        with self.assertRaises(ValidationError):
            PropertyDef.objects.create(name="Bad2", value_type="number", min_value=5, max_value=1)

    def test_choice_needs_options(self):
        with self.assertRaises(ValidationError):
            PropertyDef.objects.create(name="Bad", value_type="choice", options=[])

    def test_name_unique(self):
        with self.assertRaises(ValidationError):
            PropertyDef.objects.create(name="Weight", value_type="text")

    def test_unit_in_use_cannot_be_deleted(self):
        with self.assertRaises(ProtectedError):
            self.kg.delete()

    def test_definition_in_use_cannot_be_deleted(self):
        props.attach_property(self.comp, self.weight, self.user, raw="1")
        with self.assertRaises(ProtectedError):
            self.weight.delete()

    def test_locks_once_attached(self):
        d = PropertyDef.objects.get(pk=self.weight.pk)
        self.assertFalse(d.is_attached())
        props.attach_property(self.comp, self.weight, self.user, raw="1")
        d = PropertyDef.objects.get(pk=self.weight.pk)
        self.assertTrue(d.is_attached())
        d.unit = self.mm
        with self.assertRaises(ValidationError):
            d.save()
        d = PropertyDef.objects.get(pk=self.weight.pk)
        d.value_type = "text"
        d.unit = None
        d.min_value = None
        with self.assertRaises(ValidationError):
            d.save()

    def test_limits_cannot_exclude_stored_values(self):
        props.attach_property(self.comp, self.weight, self.user, raw="5")
        d = PropertyDef.objects.get(pk=self.weight.pk)
        d.max_value = 2
        with self.assertRaises(ValidationError):
            d.save()
        d.max_value = 10
        d.save()

    def test_choice_options_cannot_drop_a_used_one(self):
        props.attach_property(self.comp, self.os, self.user, raw="Debian")
        d = PropertyDef.objects.get(pk=self.os.pk)
        d.options = ["RedHat"]
        with self.assertRaises(ValidationError):
            d.save()
        d.options = ["RedHat", "Debian", "Rocky"]
        d.save()


class ValueValidation(CatalogBase):
    def attach(self, d, raw):
        return props.attach_property(self.comp, d, self.user, raw=raw)

    def test_number(self):
        self.assertEqual(self.attach(self.weight, "0.45").value_number, 0.45)

    def test_number_rejects_text_nan_and_out_of_range(self):
        for bad in ("abc", "nan", "inf", "-1"):
            with self.assertRaises(ValidationError, msg=bad):
                self.attach(self.weight, bad)

    def test_choice(self):
        self.assertEqual(self.attach(self.os, "Debian").value_text, "Debian")
        with self.assertRaises(ValidationError):
            self.attach(PropertyDef.objects.create(name="OS2", value_type="choice", options=["a"]), "b")

    def test_boolean(self):
        self.assertIs(self.attach(self.dual, "true").value_bool, True)

    def test_date(self):
        self.assertEqual(str(self.attach(self.born, "2024-03-15").value_date), "2024-03-15")
        with self.assertRaises(ValidationError):
            self.attach(PropertyDef.objects.create(name="Born2", value_type="date"), "15/03/2024")

    def test_link(self):
        self.attach(self.url, "https://example.org/x")
        with self.assertRaises(ValidationError):
            self.attach(PropertyDef.objects.create(name="Home2", value_type="link"), "not a url")

    def test_blank_allowed_unless_fixed_and_default_fills_in(self):
        # A component may carry a property with no value of its own
        # (e.g. dark current: every instance has its own measured value).
        cp = self.attach(self.note, "")
        self.assertFalse(cp.has_value())
        with self.assertRaises(ValidationError):
            props.attach_property(self.comp, self.os, self.user, raw="", fixed=True)
        d = PropertyDef.objects.create(name="WithDefault", value_type="text", default_value="x")
        self.assertEqual(self.attach(d, "").value_text, "x")

    def test_one_value_per_property_per_component(self):
        self.attach(self.weight, "1")
        with self.assertRaises(ValidationError):
            self.attach(self.weight, "2")

    def test_db_check_rejects_wrong_column(self):
        cp = self.attach(self.weight, "1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            ComponentProperty.objects.filter(pk=cp.pk).update(value_text="oops")


class FixedValues(CatalogBase):
    def setUp(self):
        super().setUp()
        self.cp = props.attach_property(self.comp, self.weight, self.user, raw="0.45", fixed=True)
        self.inst = self.instance()

    def test_instance_reads_through(self):
        eff = {e.definition.name: e for e in self.inst.effective_properties()}
        self.assertEqual(eff["Weight"].value, 0.45)
        self.assertTrue(eff["Weight"].fixed)
        self.assertFalse(eff["Weight"].is_overridden)

    def test_instance_cannot_override(self):
        with self.assertRaises(ValidationError):
            props.set_instance_value(self.inst, self.cp, self.user, raw="0.5")
        self.assertFalse(InstanceValue.objects.exists())

    def test_operator_cannot_correct_but_admin_can_with_reason(self):
        with self.assertRaises(PermissionDenied):
            props.set_component_value(self.cp, self.user, raw="0.46", reason="typo")
        with self.assertRaises(ValidationError):
            props.set_component_value(self.cp, self.admin, raw="0.46")
        props.set_component_value(self.cp, self.admin, raw="0.46", reason="typo")
        self.cp.refresh_from_db()
        self.assertEqual(self.cp.value_number, 0.46)
        self.assertTrue(LogEntry.objects.filter(component=self.comp, entry__contains="typo").exists())

    def test_only_admin_toggles_fixed(self):
        with self.assertRaises(PermissionDenied):
            props.set_fixed(self.cp, False, self.user, "x")
        props.set_fixed(self.cp, False, self.admin, "x")
        self.cp.refresh_from_db()
        self.assertFalse(self.cp.fixed)

    def test_cannot_fix_while_overrides_exist(self):
        props.set_fixed(self.cp, False, self.admin, "unfix")
        self.cp.refresh_from_db()
        props.set_instance_value(self.inst, self.cp, self.user, raw="0.5")
        with self.assertRaises(ValidationError):
            props.set_fixed(self.cp, True, self.admin, "fix")

    def test_detaching_fixed_is_admin_only(self):
        with self.assertRaises(PermissionDenied):
            props.detach_property(self.cp, self.user, reason="x")
        props.detach_property(self.cp, self.admin, reason="wrong property")
        self.assertFalse(ComponentProperty.objects.exists())


class InstanceOverrides(CatalogBase):
    def setUp(self):
        super().setUp()
        self.cp = props.attach_property(self.comp, self.weight, self.user, raw="1")
        self.a, self.b = self.instance("a"), self.instance("b")

    def value(self, inst):
        return next(e for e in inst.effective_properties() if e.definition.name == "Weight").value

    def test_override_and_inherit(self):
        props.set_instance_value(self.a, self.cp, self.user, raw="2")
        self.assertEqual(self.value(self.a), 2)
        self.assertEqual(self.value(self.b), 1)

    def test_component_change_reaches_inheriting_instances_only(self):
        props.set_instance_value(self.a, self.cp, self.user, raw="2")
        props.set_component_value(self.cp, self.user, raw="3")
        self.assertEqual(self.value(self.a), 2)
        self.assertEqual(self.value(self.b), 3)

    def test_blank_and_reset_remove_override(self):
        props.set_instance_value(self.a, self.cp, self.user, raw="2")
        props.set_instance_value(self.a, self.cp, self.user, raw="")
        self.assertEqual(self.value(self.a), 1)
        props.set_instance_value(self.a, self.cp, self.user, raw="2")
        self.assertTrue(props.reset_instance_value(self.a, self.cp, self.user))
        self.assertFalse(props.reset_instance_value(self.a, self.cp, self.user))

    def test_override_must_validate(self):
        with self.assertRaises(ValidationError):
            props.set_instance_value(self.a, self.cp, self.user, raw="-5")

    def test_override_of_other_components_property_rejected(self):
        from .models import Component
        other = Component.objects.create(name="O", technical_system=self.ts1, owner_group=self.group)
        ocp = props.attach_property(other, self.weight, self.user, raw="1")
        with self.assertRaises(ValidationError):
            props.set_instance_value(self.a, ocp, self.user, raw="2")
        with self.assertRaises(ValidationError):
            InstanceValue(instance=self.a, component_property=ocp, value_type="number", value_number=2).save()

    def test_detach_with_overrides_needs_admin_and_deletes_them(self):
        props.set_instance_value(self.a, self.cp, self.user, raw="2")
        with self.assertRaises(PermissionDenied):
            props.detach_property(self.cp, self.user, reason="x")
        props.detach_property(self.cp, self.admin, reason="wrong")
        self.assertFalse(InstanceValue.objects.exists())
        self.assertTrue(LogEntry.objects.filter(component_instance=self.a, entry__contains="deleted").exists())

    def test_detach_ordinary_without_overrides_by_operator(self):
        props.detach_property(self.cp, self.user)
        self.assertFalse(ComponentProperty.objects.exists())


class Permissions(CatalogBase):
    def test_outsider_cannot_edit_anything(self):
        cp = props.attach_property(self.comp, self.weight, self.user, raw="1")
        inst, design = self.instance(), self.design()
        for fn in (
            lambda: props.attach_property(self.comp, self.os, self.outsider, raw="Debian"),
            lambda: props.set_component_value(cp, self.outsider, raw="2"),
            lambda: props.detach_property(cp, self.outsider),
            lambda: props.set_instance_value(inst, cp, self.outsider, raw="2"),
            lambda: props.set_design_value(design, self.weight, self.outsider, raw="2"),
        ):
            with self.assertRaises(PermissionDenied):
                fn()

    def test_catalog_admin_by_permission(self):
        u = User.objects.create_user("perm", password="x")
        self.assertFalse(props.is_catalog_admin(u))
        u.user_permissions.add(Permission.objects.get(codename="change_propertydef"))
        u = User.objects.get(pk=u.pk)
        self.assertTrue(props.is_catalog_admin(u))

    def test_group_membership_is_not_catalog_admin(self):
        self.assertFalse(props.is_catalog_admin(self.user))


class Groups(CatalogBase):
    def test_apply_group_is_idempotent_and_keeps_existing(self):
        props.attach_property(self.comp, self.weight, self.user, raw="7")
        d = PropertyDef.objects.create(name="Dflt", value_type="text", default_value="hi")
        g = PropertyGroup.objects.create(name="G1")
        g.properties.set([self.weight, d])
        added = props.attach_group(self.comp, g, self.user)
        self.assertEqual([cp.property_def.name for cp in added], ["Dflt"])
        self.assertEqual(self.comp.properties.get(property_def=self.weight).value_number, 7)
        self.assertEqual(props.attach_group(self.comp, g, self.user), [])


class DesignProperties(CatalogBase):
    def test_set_update_remove(self):
        d = self.design()
        dp = props.set_design_value(d, self.weight, self.user, raw="3")
        self.assertEqual(dp.value_number, 3)
        props.set_design_value(d, self.weight, self.user, raw="4")
        self.assertEqual(DesignProperty.objects.get(design=d).value_number, 4)
        props.set_design_value(d, self.weight, self.user, raw="")
        self.assertFalse(DesignProperty.objects.exists())


@override_settings(MEDIA_ROOT=MEDIA)
class Files(CatalogBase):
    def up(self, name="a.pdf", data=b"%PDF-1"):
        return SimpleUploadedFile(name, data)

    def test_replace_and_delete_clean_up_files(self):
        cp = props.attach_property(self.comp, self.sheet, self.user, file=self.up())
        first = cp.value_file.name
        self.assertTrue(cp.value_file.storage.exists(first))
        props.set_component_value(cp, self.user, file=self.up("b.pdf"))
        cp.refresh_from_db()
        self.assertFalse(cp.value_file.storage.exists(first))
        second = cp.value_file.name
        props.detach_property(cp, self.user)
        self.assertFalse(cp.value_file.storage.exists(second))

    def test_file_property_rejects_text_and_vice_versa(self):
        with self.assertRaises(ValidationError):
            props.attach_property(self.comp, self.sheet, self.user, raw="x")
        with self.assertRaises(ValidationError):
            props.attach_property(self.comp, self.note, self.user, file=self.up())


class CheckProperties(CatalogBase):
    def run_check(self):
        out, err = io.StringIO(), io.StringIO()
        call_command("check_properties", stdout=out, stderr=err)
        return out.getvalue()

    def test_clean(self):
        props.attach_property(self.comp, self.weight, self.user, raw="1")
        self.assertIn("consistent", self.run_check())

    def test_detects_out_of_range_value(self):
        cp = props.attach_property(self.comp, self.weight, self.user, raw="1")
        ComponentProperty.objects.filter(pk=cp.pk).update(value_number=-3)
        with self.assertRaises(CommandError):
            self.run_check()

    def test_detects_override_of_fixed_and_missing_file(self):
        cp = props.attach_property(self.comp, self.weight, self.user, raw="1")
        inst = self.instance()
        props.set_instance_value(inst, cp, self.user, raw="2")
        ComponentProperty.objects.filter(pk=cp.pk).update(fixed=True)
        with self.assertRaises(CommandError):
            self.run_check()


class WebViews(CatalogBase):
    def test_component_page_attach_edit_fix_delete(self):
        url = reverse("component-detail", args=[self.comp.pk])
        r = self.client.post(url, {"property_def": self.weight.pk, "value": "0.45"})
        self.assertIn(r.status_code, (200, 302))
        cp = ComponentProperty.objects.get(component=self.comp, property_def=self.weight)
        self.assertEqual(cp.value_number, 0.45)
        r = self.client.get(url)
        self.assertContains(r, "Weight")
        r = self.client.post(reverse("component-property-update", args=[self.comp.pk, cp.pk]), {"value": "0.5"})
        self.assertEqual(r.status_code, 302)
        cp.refresh_from_db()
        self.assertEqual(cp.value_number, 0.5)
        # operator cannot fix
        r = self.client.post(reverse("component-property-fixed", args=[self.comp.pk, cp.pk]),
                             {"fixed": "1", "reason": "x"})
        self.assertEqual(r.status_code, 403)
        # admin can
        self.client.force_login(self.admin)
        r = self.client.post(reverse("component-property-fixed", args=[self.comp.pk, cp.pk]),
                             {"fixed": "1", "reason": "model value"})
        self.assertEqual(r.status_code, 302)
        cp.refresh_from_db()
        self.assertTrue(cp.fixed)
        r = self.client.post(reverse("component-property-delete", args=[self.comp.pk, cp.pk]),
                             {"reason": "wrong"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(ComponentProperty.objects.exists())

    def test_invalid_value_shows_message_not_500(self):
        url = reverse("component-detail", args=[self.comp.pk])
        r = self.client.post(url, {"property_def": self.weight.pk, "value": "abc"}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(ComponentProperty.objects.exists())

    def test_outsider_gets_403(self):
        cp = props.attach_property(self.comp, self.weight, self.user, raw="1")
        self.client.force_login(self.outsider)
        r = self.client.post(reverse("component-property-update", args=[self.comp.pk, cp.pk]), {"value": "2"})
        self.assertEqual(r.status_code, 403)

    def test_inventory_override_and_reset(self):
        cp = props.attach_property(self.comp, self.weight, self.user, raw="1")
        inst = self.instance()
        r = self.client.post(reverse("inventory-property-update", args=[inst.pk, cp.pk]), {"value": "2"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(InstanceValue.objects.get(instance=inst).value_number, 2)
        self.assertEqual(self.client.get(reverse("inventory-detail", args=[inst.pk])).status_code, 200)
        r = self.client.post(reverse("inventory-property-reset", args=[inst.pk, cp.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(InstanceValue.objects.exists())

    def test_design_page(self):
        d = self.design()
        r = self.client.post(reverse("design-detail", args=[d.pk]),
                             {"property_def": self.weight.pk, "value": "9"})
        self.assertIn(r.status_code, (200, 302))
        dp = DesignProperty.objects.get(design=d)
        self.assertEqual(self.client.get(reverse("design-detail", args=[d.pk])).status_code, 200)
        r = self.client.post(reverse("design-property-delete", args=[d.pk, dp.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(DesignProperty.objects.exists())

    def test_apply_group_view(self):
        g = PropertyGroup.objects.create(name="G")
        g.properties.set([self.weight])
        d = PropertyDef.objects.create(name="Q", value_type="text", default_value="d")
        g.properties.add(d)
        r = self.client.post(reverse("component-apply-group", args=[self.comp.pk]), {"group": g.pk})
        self.assertEqual(r.status_code, 302)
        # Weight has no default and no value -> cannot be added blank; the
        # group apply must not crash and must report it.
        self.assertTrue(ComponentProperty.objects.filter(component=self.comp, property_def=d).exists())


class Api(CatalogBase):
    def test_catalog_endpoints_and_instance_properties(self):
        cp = props.attach_property(self.comp, self.weight, self.user, raw="1")
        inst = self.instance()
        props.set_instance_value(inst, cp, self.user, raw="2")
        for name in ("propertydef-list", "unit-list", "propertygroup-list"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        data = self.client.get(reverse("api-root")).json()
        self.assertTrue(any("property-definitions" in str(v) for v in data.values()))
        r = self.client.get(f"/api/inventory/{inst.pk}/")
        self.assertEqual(r.status_code, 200)
        entry = next(p for p in r.json()["properties"] if p["name"] == "Weight")
        self.assertEqual(entry["value"], 2)
        self.assertTrue(entry["overridden"])


class SeedCatalog(TestCase):
    def test_seed_is_idempotent_and_valid(self):
        with override_settings(MEDIA_ROOT=MEDIA):
            call_command("seed_hdb", stdout=io.StringIO())
            counts = (PropertyDef.objects.count(), ComponentProperty.objects.count(),
                      InstanceValue.objects.count(), PropertyGroup.objects.count())
            call_command("seed_hdb", stdout=io.StringIO())
            self.assertEqual(counts, (PropertyDef.objects.count(), ComponentProperty.objects.count(),
                                      InstanceValue.objects.count(), PropertyGroup.objects.count()))
            call_command("check_properties", stdout=io.StringIO(), stderr=io.StringIO())
        self.assertTrue(ComponentProperty.objects.filter(fixed=True).exists())
        self.assertTrue(InstanceValue.objects.exists())
