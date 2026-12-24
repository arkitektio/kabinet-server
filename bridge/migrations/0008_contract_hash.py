"""A definition's hash is its contract, as rekuest's is, and port groups leave the model.

The hash counts key, version, kind, statefulness and the shape of the ports, without empty
values. A definition does not store its key and version, so the new hash is computed from the
inspections that declare it, found by its old hash. Two definitions that differed only in their
texts or widgets become one, the newer, with the flavours, collections and protocols of both.

The ``port_groups`` column stays, with a default: the previous release writes it.
"""

import hashlib
import json
from collections import defaultdict

from django.db import migrations, models

#: What the hash was computed from until now.
HASHED = (
    "name",
    "description",
    "args",
    "returns",
    "stateful",
    "is_test_for",
    "collections",
    "key",
    "version",
    "kind",
    "port_groups",
)


def digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def old_hash(definition: dict) -> str:
    return digest({key: definition[key] for key in HASHED if key in definition})


def filled(fields: dict) -> dict:
    return {key: value for key, value in fields.items() if value}


def shape(port: dict) -> dict:
    """What of a stored port the hash counts."""
    return filled(
        {
            **{
                key: port.get(key)
                for key in (
                    "key",
                    "kind",
                    "identifier",
                    "nullable",
                    "dimension",
                    "reference_unit",
                )
            },
            "choices": [choice["value"] for choice in port.get("choices") or []],
            "children": [shape(child) for child in port.get("children") or []],
            **{
                side: [
                    {key: item.get(key) for key in ("key", "operator", "value")}
                    for item in port.get(side) or []
                ]
                for side in ("requires", "provides")
            },
        }
    )


def new_hash(definition: dict) -> str:
    return digest(
        filled(
            {
                "key": definition.get("key"),
                "version": definition.get("version"),
                "kind": definition.get("kind"),
                "stateful": definition.get("stateful"),
                "args": [shape(port) for port in definition.get("args") or []],
                "returns": [shape(port) for port in definition.get("returns") or []],
            }
        )
    )


def rehash(apps, schema_editor) -> None:
    Flavour = apps.get_model("bridge", "Flavour")
    Definition = apps.get_model("bridge", "Definition")

    renamed: dict[str, str] = {}
    for flavour in Flavour.objects.only("id", "inspection", "action_logos").iterator():
        for implementation in (flavour.inspection or {}).get("implementations") or []:
            definition = implementation.get("definition")
            if definition:
                renamed[old_hash(definition)] = new_hash(definition)
        logos = {
            renamed.get(hashed, hashed): key
            for hashed, key in (flavour.action_logos or {}).items()
        }
        if logos != flavour.action_logos:
            Flavour.objects.filter(pk=flavour.pk).update(action_logos=logos)

    same = defaultdict(list)
    for definition in Definition.objects.only("id", "hash", "organization").order_by(
        "-pk"
    ):
        hashed = renamed.get(definition.hash, definition.hash)
        same[definition.organization_id, hashed].append(definition)
    for (_, hashed), (kept, *others) in same.items():
        for other in others:
            for relation in ("flavours", "collections", "protocols", "is_test_for"):
                getattr(kept, relation).add(*getattr(other, relation).all())
            for test in other.tests.all():
                test.is_test_for.add(kept)
            other.delete()
        Definition.objects.filter(pk=kept.pk).update(hash=hashed)


class Migration(migrations.Migration):
    dependencies = [
        ("bridge", "0007_trigram"),
    ]

    operations = [
        migrations.AlterField(
            model_name="definition",
            name="port_groups",
            field=models.JSONField(
                default=list,
                db_default=[],
                help_text="Intercae that we use to interpret the meta data",
            ),
        ),
        migrations.RunPython(rehash, migrations.RunPython.noop),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(model_name="definition", name="port_groups"),
            ],
        ),
    ]
