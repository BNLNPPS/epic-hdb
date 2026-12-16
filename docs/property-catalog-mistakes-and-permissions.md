# HDB property catalog: fixed values, mistake handling and permissions

Status: design notes from the 2026-12-15 discussion, not yet decided or implemented.
Context: the catalog-based design replaces the template/YAML design. Units, properties and groups live in an admin-curated catalog. Operators pick from it.

Agreed on both points: the catalog is admin-only, covering units, properties and groups. Operators pick from it and never create entries. For immutability and mistakes, first pin down what "immutable" means, because it is really two different things.

## Fixed values (what was described)

A fixed value belongs to the component and is inherited by every instance, like the 5 V on the IC. Store it only on `ComponentProperty` with `fixed = true`, and let instances read through to it. No per-instance copies exist, and `InstanceValue` rows are refused for that property.

This avoids a trap. The rule "can't delete once propagated" would otherwise make a fixed property undeletable, since it exists on every instance by definition. With read-through, nothing is copied, so there is nothing to block.

## Handling mistakes

| Mistake | Handling |
|---|---|
| Wrong fixed value (5 V should be 3.3 V) | Admin edits it once at component level. All instances see the correction at once. Reason text required, and the old and new values go to `LogEntry`. |
| Hardware genuinely changed | Not a correction. Create a new component (a revision) instead, so old instances keep their true values. This should be written in the operator guide. |
| Wrong instance value | Any operator can edit it. Logged. |
| Typo in name or label | Admin edits freely. |
| Wrong unit or type | Locked once the property is attached anywhere. Retire it, create a corrected one, and re-enter the values. |
| `fixed` switched on when instances already have overrides | Rejected with a list of those instances. The admin clears the overrides explicitly, then retries. |
| `fixed` switched off | Allowed. Existing effective values stay the same, and instances may now override. |
| Property attached by mistake | Operator can detach it if no instance values exist. Otherwise admin only, and the values are logged. |
| Catalog property deleted | Not allowed while attached anywhere. Retire it, which hides it from the picker. |

## Who can do what

| Action | Operator | Admin |
|---|---|---|
| Add or edit units, properties, groups | no | yes |
| Retire a property or change `fixed` | no | yes |
| Attach a property to a component and set its value (including the fixed value, once, at that time) | yes | yes |
| Edit a fixed value afterwards | no | yes (reason required) |
| Set instance values on non-fixed properties | yes | yes |

## Enforcement

Some of these rules span tables, for example "no instance row for a fixed property". The database can't check them with a plain constraint, so they run in `save()` and in the `check_properties` command.

## Open questions

1. Is "immutable" only the component-fixed kind? Instances might also need write-once values, such as a serial number that can't change after registration. That is a different feature, and it should be kept separate if it is wanted.
2. Is "admin" the Django superuser flag, or a dedicated catalog-admin group? A group is slightly more work, but it avoids giving full superuser power to people who only curate the catalog.
