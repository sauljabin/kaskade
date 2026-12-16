import json
import os
import struct
import tempfile
import unittest
from base64 import b64encode
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from confluent_kafka.schema_registry.protobuf import (
    ProtobufDeserializer as ConfluentProtobufDeserializer,
)
from confluent_kafka.serialization import MessageField
from fastavro import schemaless_writer
from fastavro.schema import load_schema
from google.protobuf.descriptor_pb2 import (
    FieldDescriptorProto,
    FileDescriptorProto,
    FileDescriptorSet,
)
from google.protobuf.descriptor_pool import DescriptorPool
from google.protobuf.message import DecodeError, Message
from google.protobuf.message_factory import GetMessageClass

from kaskade.configs import CONFLUENT
from kaskade.deserializers import (
    AvroDeserializer,
    BooleanDeserializer,
    BytesEncoding,
    ConfluentRegistryDeserializer,
    DefaultDeserializer,
    Deserialization,
    DeserializationError,
    DeserializerPool,
    DoubleDeserializer,
    FloatDeserializer,
    IntegerDeserializer,
    JsonDeserializer,
    LongDeserializer,
    ProtobufDeserializer,
    RegistryDeserializer,
    StringDeserializer,
)
from kaskade.models import Header, Record
from kaskade.record_export import record_json
from tests import faker


def py_to_avro(schema_path: str, data: dict[str, object]) -> bytes:
    buffer = BytesIO()
    schemaless_writer(buffer, load_schema(schema_path), data)
    return buffer.getvalue()


def apicurio_type_ref(name: str) -> bytes:
    encoded = name.encode()
    message = b"\x0a" + bytes([len(encoded)]) + encoded
    return bytes([len(message)]) + message


AVRO_SCHEMA = {
    "name": "User",
    "type": "record",
    "fields": [{"name": "name", "type": "string"}],
}


def protobuf_user_model() -> tuple[FileDescriptorProto, type[Message]]:
    descriptor = FileDescriptorProto(name="user.proto", syntax="proto3")
    user_descriptor = descriptor.message_type.add(name="User")
    user_descriptor.field.add(
        name="name",
        number=1,
        label=FieldDescriptorProto.LABEL_OPTIONAL,
        type=FieldDescriptorProto.TYPE_STRING,
    )
    pool = DescriptorPool()
    pool.Add(descriptor)
    return descriptor, GetMessageClass(pool.FindMessageTypeByName("User"))


PROTOBUF_DESCRIPTOR, User = protobuf_user_model()


def registry_protobuf_schema(
    descriptor: FileDescriptorProto,
    references: list[SimpleNamespace] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        schema_str=b64encode(descriptor.SerializeToString()).decode("ascii"),
        schema_type="PROTOBUF",
        references=references or [],
    )


class TestDeserializer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(cls.temp_directory.name)
        cls.avro_path = str(directory / "user.avsc")
        Path(cls.avro_path).write_text(json.dumps(AVRO_SCHEMA), encoding="utf-8")
        cls.descriptor_path = str(directory / "user.desc")
        descriptor_set = FileDescriptorSet(file=[PROTOBUF_DESCRIPTOR])
        Path(cls.descriptor_path).write_bytes(descriptor_set.SerializeToString())

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_directory.cleanup()

    def test_missing_deserializer_configuration_raises_deserialization_error(self):
        pool = DeserializerPool()

        missing_configurations = {
            Deserialization.REGISTRY: "Schema Registry is not configured",
            Deserialization.AVRO: "Avro is not configured",
            Deserialization.PROTOBUF: "Protobuf is not configured",
        }
        for deserialization, message in missing_configurations.items():
            with (
                self.subTest(deserialization=deserialization),
                self.assertRaisesRegex(DeserializationError, message),
            ):
                pool.get(deserialization)

    def test_pool_reuses_configured_deserializers(self):
        pool = DeserializerPool()

        self.assertIs(pool.get(Deserialization.STRING), pool.get(Deserialization.STRING))
        self.assertIs(pool.default_deserializer, pool.get(Deserialization.BYTES))

    def test_pool_closes_registry_deserializer(self):
        pool = DeserializerPool()
        pool.registry_deserializer = MagicMock()

        pool.close()

        pool.registry_deserializer.close.assert_called_once_with()

    def test_header_falls_back_to_binary_value_for_deserialization_error(self):
        value = b"invalid"
        deserializer = MagicMock()
        deserializer.deserialize.side_effect = DeserializationError("invalid data")
        header = Header(value=value, value_deserializer=deserializer)

        self.assertEqual(value, header.value_deserialized())
        self.assertEqual(value, header.value_deserialized())
        self.assertEqual("aW52YWxpZA==", header.value_str())
        outcome = header.value_outcome()
        self.assertEqual(Deserialization.STRING, outcome.requested)
        self.assertEqual(value, outcome.content)
        self.assertEqual(BytesEncoding.BASE64, outcome.bytes_encoding)
        self.assertTrue(outcome.used_fallback)
        self.assertEqual("invalid data", str(outcome.error))
        self.assertEqual(
            {
                "key": "",
                "value": "aW52YWxpZA==",
                "error": {
                    "message": "invalid data",
                    "fallback": "BYTES",
                    "encoding": "BASE64",
                },
            },
            header.dict(),
        )
        deserializer.deserialize.assert_called_once_with(value)

    def test_header_falls_back_for_malformed_integer(self):
        value = b"586"
        header = Header(value=value, value_deserializer=IntegerDeserializer())

        self.assertEqual(value, header.value_deserialized())

    def test_header_keeps_valid_and_null_values_minimal(self):
        deserializer = StringDeserializer()

        self.assertEqual(
            {"key": "source", "value": "storefront"},
            Header("source", b"storefront", deserializer).dict(),
        )
        self.assertEqual(
            {"key": "nullable", "value": None},
            Header("nullable", None, deserializer).dict(),
        )

    def test_null_content_uses_json_literal_for_display(self):
        record = Record()
        header = Header("nullable", None)

        self.assertEqual("null", record.key_str())
        self.assertEqual("null", record.value_str())
        self.assertEqual("null", header.value_str())
        self.assertEqual("nullable:null", str(header))

    def test_record_caches_successful_deserialization(self):
        key_deserializer = MagicMock()
        key_deserializer.deserialize.return_value = "customer-1"
        value_deserializer = MagicMock()
        value_deserializer.deserialize.return_value = {"total": 10}
        record = Record(
            topic="orders",
            key=b"customer-1",
            value=b"payload",
            key_deserializer=key_deserializer,
            value_deserializer=value_deserializer,
        )

        self.assertEqual("customer-1", record.key_str())
        self.assertEqual("customer-1", record.key_str())
        self.assertEqual("{'total': 10}", record.value_str())
        self.assertEqual("{'total': 10}", record.value_str())
        key_deserializer.deserialize.assert_called_once()
        value_deserializer.deserialize.assert_called_once()

    def test_record_boolean_strings_use_json_literals(self):
        deserializer = BooleanDeserializer()
        record = Record(
            key=struct.pack(">?", False),
            value=struct.pack(">?", True),
            key_deserializer=deserializer,
            value_deserializer=deserializer,
        )

        self.assertEqual("false", record.key_str())
        self.assertEqual("true", record.value_str())
        self.assertIs(record.dict()["key"]["content"], False)
        self.assertIs(record.dict()["value"]["content"], True)

    def test_record_bytes_support_every_output_encoding(self):
        data = b"Hello world"
        encodings = {
            BytesEncoding.BASE64: ("SGVsbG8gd29ybGQ=", "SGVsbG8gd29ybGQ="),
            BytesEncoding.HEX: ("48656c6c6f20776f726c64", "48656c6c6f20776f726c64"),
            BytesEncoding.BYTE_ARRAY: (
                [72, 101, 108, 108, 111, 32, 119, 111, 114, 108, 100],
                "[72, 101, 108, 108, 111, 32, 119, 111, 114, 108, 100]",
            ),
            BytesEncoding.ESCAPED: ("Hello world", "Hello world"),
        }

        for bytes_encoding, (json_data, display) in encodings.items():
            record = Record(key=data, key_bytes_encoding=bytes_encoding)

            with self.subTest(bytes_encoding=bytes_encoding):
                self.assertEqual(
                    json_data,
                    record.dict()["key"]["content"],
                )
                self.assertEqual(
                    "BYTES",
                    record.dict()["key"]["deserializer"],
                )
                self.assertEqual(bytes_encoding.name, record.dict()["key"]["encoding"])
                self.assertEqual(
                    record.dict(),
                    json.loads(record_json(record)),
                )
                self.assertEqual(display, record.key_str())

    def test_escaped_bytes_are_language_neutral(self):
        record = Record(
            key=b"Hello\\world\x00\n\xff",
            key_bytes_encoding=BytesEncoding.ESCAPED,
        )

        self.assertEqual(r"Hello\\world\x00\x0a\xff", record.key_str())
        self.assertEqual(r"Hello\\world\x00\x0a\xff", record.dict()["key"]["content"])

    def test_null_content_omits_schema_and_bytes_encoding_for_every_deserializer(self):
        for deserialization in Deserialization:
            with self.subTest(deserialization=deserialization):
                field = Record(key_deserialization=deserialization).dict()["key"]

                self.assertEqual(
                    {
                        "content": None,
                        "deserializer": deserialization.name,
                    },
                    field,
                )

    def test_record_propagates_unexpected_deserialization_errors(self):
        for exception in (RuntimeError("unexpected"), IndexError("unexpected")):
            deserializer = MagicMock()
            deserializer.deserialize.side_effect = exception
            record = Record(key=b"payload", key_deserializer=deserializer)

            with (
                self.subTest(exception=type(exception).__name__),
                self.assertRaisesRegex(type(exception), "unexpected"),
            ):
                record.key_str()

    def test_record_falls_back_for_malformed_integer(self):
        record = Record(
            topic="integer",
            key=b"586",
            key_deserialization=Deserialization.INTEGER,
            key_deserializer=IntegerDeserializer(),
            key_bytes_encoding=BytesEncoding.HEX,
        )

        self.assertEqual(
            {
                "content": "NTg2",
                "deserializer": "INTEGER",
                "error": {
                    "message": "unpack requires a buffer of 4 bytes",
                    "fallback": "BYTES",
                    "encoding": "BASE64",
                },
            },
            record.dict()["key"],
        )

    def test_header_propagates_unexpected_errors(self):
        deserializer = MagicMock()
        deserializer.deserialize.side_effect = RuntimeError("unexpected")
        header = Header(value=b"invalid", value_deserializer=deserializer)

        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            header.value_deserialized()

    def test_string_deserialization(self):
        expected_value = faker.word()
        deserializer = StringDeserializer()

        result = deserializer.deserialize(expected_value.encode("utf-8"))

        self.assertEqual(expected_value, result)

    def test_integer_deserialization(self):
        expected_value = faker.random_int(10, 100)
        deserializer = IntegerDeserializer()

        result = deserializer.deserialize(struct.pack(">i", expected_value))

        self.assertEqual(expected_value, result)

    def test_fixed_width_deserializers_normalize_invalid_payload_size(self):
        deserializers = (
            BooleanDeserializer(),
            IntegerDeserializer(),
            LongDeserializer(),
            FloatDeserializer(),
            DoubleDeserializer(),
        )

        for deserializer in deserializers:
            with (
                self.subTest(deserializer=type(deserializer).__name__),
                self.assertRaisesRegex(DeserializationError, "unpack requires") as raised,
            ):
                deserializer.deserialize(b"586")

            self.assertIsInstance(raised.exception.__cause__, struct.error)

    def test_default_deserialization(self):
        expected_value = os.urandom(10)
        deserializer = DefaultDeserializer()

        result = deserializer.deserialize(expected_value)

        self.assertEqual(expected_value, result)

    def test_boolean_deserialization(self):
        expected_value = faker.pybool()
        deserializer = BooleanDeserializer()

        result = deserializer.deserialize(struct.pack(">?", expected_value))

        self.assertEqual(expected_value, result)

    def test_long_deserialization(self):
        expected_value = faker.pyint()
        deserializer = LongDeserializer()

        result = deserializer.deserialize(struct.pack(">q", expected_value))

        self.assertEqual(expected_value, result)

    def test_double_deserialization(self):
        expected_value = faker.pyfloat()
        deserializer = DoubleDeserializer()

        result = deserializer.deserialize(struct.pack(">d", expected_value))

        self.assertEqual(expected_value, result)

    def test_float_deserialization(self):
        expected_value = faker.pyfloat(positive=True, min_value=10, max_value=100, right_digits=2)
        deserializer = FloatDeserializer()

        result = deserializer.deserialize(struct.pack(">f", expected_value))

        self.assertEqual(round(expected_value, 2), round(result, 2))

    def test_json_deserialization(self):
        expected_value = faker.pydict(5, value_types=[str, int, float, bool])
        deserializer = JsonDeserializer()

        result = deserializer.deserialize(json.dumps(expected_value).encode("utf-8"))

        self.assertEqual(expected_value, result)

    def test_json_deserialization_with_magic_byte(self):
        expected_value = faker.pydict(5, value_types=[str, int, float, bool])
        deserializer = JsonDeserializer({"framing": "confluent"})

        binaries = b"\x00\x00\x00\x00\x00" + json.dumps(expected_value).encode("utf-8")
        result = deserializer.deserialize(binaries)

        self.assertEqual(expected_value, result)

    def test_json_deserialization_with_apicurio_framing(self):
        expected_value = {"name": "Jonathan Rivers"}
        deserializer = JsonDeserializer({"framing": "apicurio"})
        payload = json.dumps(expected_value).encode("utf-8")

        result = deserializer.deserialize(struct.pack(">bI", 0, 42) + payload)

        self.assertEqual(expected_value, result)

    def test_json_schema_validation_fails_one_field_without_echoing_content(self):
        schema_path = Path(self.temp_directory.name) / "order.json"
        schema_path.write_text(
            json.dumps({"type": "object", "properties": {"total": {"type": "integer"}}}),
            encoding="utf-8",
        )
        deserializer = JsonDeserializer({"value": str(schema_path), "value.framing": "confluent"})
        framed = b"\x00\x00\x00\x00\x01"
        record = Record(
            topic="orders",
            key=b'{"total": "secret"}',
            value=framed + b'{"total": "secret"}',
            key_deserializer=deserializer,
            value_deserializer=deserializer,
            key_deserialization=Deserialization.JSON,
            value_deserialization=Deserialization.JSON,
        )

        self.assertEqual(
            {"total": 10},
            deserializer.deserialize(framed + b'{"total": 10}', "orders", MessageField.VALUE),
        )
        self.assertEqual({"total": "secret"}, record.dict()["key"]["content"])
        value = record.dict()["value"]
        self.assertEqual(
            {
                "message": "JSON Schema validation failed: $.total expected type integer",
                "fallback": "BYTES",
                "encoding": "BASE64",
            },
            value["error"],
        )
        self.assertNotIn("secret", value["error"]["message"])

    def test_json_raw_framing_does_not_infer_confluent_header(self):
        payload = b"\x00\x00\x00\x00\x01{}"

        with self.assertRaises((UnicodeDecodeError, json.JSONDecodeError)):
            JsonDeserializer().deserialize(payload, "orders", MessageField.VALUE)

    def test_json_framing_can_differ_between_key_and_value(self):
        expected_value = {"active": True}
        encoded = json.dumps(expected_value).encode("utf-8")
        deserializer = JsonDeserializer(
            {
                "framing": "confluent",
                "key.framing": "raw",
            }
        )

        self.assertEqual(
            expected_value,
            deserializer.deserialize(encoded, "orders", MessageField.KEY),
        )
        self.assertEqual(
            expected_value,
            deserializer.deserialize(
                b"\x00\x00\x00\x00\x01" + encoded,
                "orders",
                MessageField.VALUE,
            ),
        )

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_deserializer_closes_confluent_registry_client(self, mock_sr_client_class):
        deserializer = RegistryDeserializer({})

        deserializer.close()

        mock_sr_client_class.return_value.close.assert_called_once_with()

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_deserialization_avro(self, mock_sr_client_class):
        expected_value = {"name": "Pedro Pascal"}

        mock_sr_client_class.return_value.get_schema.return_value.schema_str = json.dumps(
            AVRO_SCHEMA
        )
        mock_sr_client_class.return_value.get_schema.return_value.schema_type = "AVRO"

        encoded = py_to_avro(self.avro_path, expected_value)

        deserializer = RegistryDeserializer({})

        result = deserializer.deserialize(b"\x00\x00\x00\x00\x00" + encoded, "", MessageField.VALUE)

        self.assertEqual(expected_value, result)

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_avro_normalizes_corrupt_payload_error(self, mock_sr_client_class):
        schema = mock_sr_client_class.return_value.get_schema.return_value
        schema.schema_str = json.dumps(AVRO_SCHEMA)
        schema.schema_type = "AVRO"
        deserializer = RegistryDeserializer({})

        with self.assertRaises(DeserializationError) as raised:
            deserializer.deserialize(
                b"\x00\x00\x00\x00\x00\xff",
                "orders",
                MessageField.VALUE,
            )

        self.assertEqual("Truncated Avro payload", str(raised.exception))
        self.assertIsInstance(raised.exception.__cause__, EOFError)

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_avro_normalizes_invalid_union_index_error(self, mock_sr_client_class):
        schema = mock_sr_client_class.return_value.get_schema.return_value
        schema.schema_str = json.dumps(
            {
                "name": "User",
                "type": "record",
                "fields": [{"name": "name", "type": ["null", "string"]}],
            }
        )
        schema.schema_type = "AVRO"
        deserializer = RegistryDeserializer({})

        with self.assertRaises(DeserializationError) as raised:
            deserializer.deserialize(
                b"\x00\x00\x00\x00\x00\x08",
                "orders",
                MessageField.VALUE,
            )

        self.assertIsInstance(raised.exception.__cause__, IndexError)

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_deserialization_json(self, mock_sr_client_class):
        expected_value = {"name": "Pedro Pascal"}
        expected_json = json.dumps(expected_value)

        mock_sr_client_class.return_value.get_schema.return_value.schema_str = expected_json
        mock_sr_client_class.return_value.get_schema.return_value.schema_type = "JSON"

        deserializer = RegistryDeserializer({})

        result = deserializer.deserialize(
            b"\x00\x00\x00\x00\x00" + expected_json.encode(), "", MessageField.VALUE
        )

        self.assertEqual(expected_value, result)

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_deserialization_protobuf_without_generated_class(self, mock_sr_client_class):
        registry_client = mock_sr_client_class.return_value
        registry_client.get_schema.return_value = registry_protobuf_schema(PROTOBUF_DESCRIPTOR)
        deserializer = RegistryDeserializer({})
        user = User(name="Pedro Pascal")

        result = deserializer.deserialize(
            b"\x00\x00\x00\x00\x0c\x00" + user.SerializeToString(),
            "users",
            MessageField.VALUE,
        )

        self.assertEqual({"name": "Pedro Pascal"}, result)
        self.assertEqual(
            [((12,), {}), ((12,), {"fmt": "serialized"})],
            [(call.args, call.kwargs) for call in registry_client.get_schema.call_args_list],
        )
        registry_client.clear_caches.assert_called_once_with()

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_protobuf_uses_message_indexes_for_nested_messages(self, mock_sr_client_class):
        descriptor = FileDescriptorProto(name="event.proto", package="events", syntax="proto3")
        outer = descriptor.message_type.add(name="Envelope")
        nested = outer.nested_type.add(name="Created")
        nested.field.add(
            name="id",
            number=1,
            label=FieldDescriptorProto.LABEL_OPTIONAL,
            type=FieldDescriptorProto.TYPE_STRING,
        )
        pool = DescriptorPool()
        pool.Add(descriptor)
        created_class = GetMessageClass(pool.FindMessageTypeByName("events.Envelope.Created"))
        created = created_class(id="evt-42")
        mock_sr_client_class.return_value.get_schema.return_value = registry_protobuf_schema(
            descriptor
        )

        result = RegistryDeserializer({}).deserialize(
            b"\x00\x00\x00\x00\x07\x04\x00\x00" + created.SerializeToString(),
            "events",
            MessageField.VALUE,
        )

        self.assertEqual({"id": "evt-42"}, result)

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_protobuf_resolves_schema_references(self, mock_sr_client_class):
        address_descriptor = FileDescriptorProto(
            name="address.proto", package="models", syntax="proto3"
        )
        address = address_descriptor.message_type.add(name="Address")
        address.field.add(
            name="city",
            number=1,
            label=FieldDescriptorProto.LABEL_OPTIONAL,
            type=FieldDescriptorProto.TYPE_STRING,
        )
        user_descriptor = FileDescriptorProto(
            name="user.proto",
            package="models",
            syntax="proto3",
            dependency=["address.proto"],
        )
        user = user_descriptor.message_type.add(name="User")
        user.field.add(
            name="address",
            number=1,
            label=FieldDescriptorProto.LABEL_OPTIONAL,
            type=FieldDescriptorProto.TYPE_MESSAGE,
            type_name=".models.Address",
        )
        pool = DescriptorPool()
        pool.Add(address_descriptor)
        pool.Add(user_descriptor)
        user_class = GetMessageClass(pool.FindMessageTypeByName("models.User"))
        value = user_class()
        value.address.city = "Quito"

        reference = SimpleNamespace(name="address.proto", subject="address", version=3)
        registry_client = mock_sr_client_class.return_value
        registry_client.get_schema.return_value = registry_protobuf_schema(
            user_descriptor, [reference]
        )
        registry_client.get_version.return_value = SimpleNamespace(
            schema=registry_protobuf_schema(address_descriptor)
        )

        result = RegistryDeserializer({}).deserialize(
            b"\x00\x00\x00\x00\x09\x00" + value.SerializeToString(),
            "users",
            MessageField.VALUE,
        )

        self.assertEqual({"address": {"city": "Quito"}}, result)
        registry_client.get_version.assert_called_once_with(
            "address", 3, deleted=True, fmt="serialized"
        )

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_protobuf_rejects_malformed_message_indexes(self, mock_sr_client_class):
        mock_sr_client_class.return_value.get_schema.return_value = registry_protobuf_schema(
            PROTOBUF_DESCRIPTOR
        )

        with self.assertRaisesRegex(DeserializationError, "Unexpected EOF"):
            RegistryDeserializer({}).deserialize(
                b"\x00\x00\x00\x00\x01\x02",
                "users",
                MessageField.VALUE,
            )

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_metadata_uses_a_unique_registration_and_caches_it(self, mock_sr_client_class):
        registry_client = mock_sr_client_class.return_value
        registry_client.get_schema.return_value.schema_type = "JSON"
        registry_client.get_schema_versions.return_value = [
            SimpleNamespace(subject="orders-key", version=2)
        ]
        deserializer = ConfluentRegistryDeserializer({})
        deserializer.json_deserializer = MagicMock(return_value={"id": "order-1049"})
        payload = b"\x00\x00\x00\x00\x0c{}"

        first = deserializer.deserialize_with_metadata(payload, "orders", MessageField.KEY)
        second = deserializer.deserialize_with_metadata(payload, "orders", MessageField.KEY)

        self.assertEqual({"id": "order-1049"}, first.content)
        self.assertEqual(first, second)
        self.assertIsNotNone(first.schema)
        self.assertEqual(
            {
                "provider": CONFLUENT,
                "id": 12,
                "subject": "orders-key",
                "version": 2,
                "type": "JSON",
            },
            first.schema.dict(),
        )
        registry_client.get_schema_versions.assert_called_once_with(12)

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_metadata_prefers_the_conventional_field_subject(self, mock_sr_client_class):
        registry_client = mock_sr_client_class.return_value
        registry_client.get_schema.return_value.schema_type = "AVRO"
        registry_client.get_schema_versions.return_value = [
            SimpleNamespace(subject="shared-order", version=1),
            SimpleNamespace(subject="orders-value", version=5),
        ]
        deserializer = ConfluentRegistryDeserializer({})
        deserializer.avro_deserializer = MagicMock(return_value={"status": "shipped"})

        result = deserializer.deserialize_with_metadata(
            b"\x00\x00\x00\x00\x1bpayload",
            "orders",
            MessageField.VALUE,
        )

        self.assertIsNotNone(result.schema)
        self.assertEqual("orders-value", result.schema.subject)
        self.assertEqual(5, result.schema.version)

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_metadata_is_null_when_registrations_are_ambiguous(self, mock_sr_client_class):
        registry_client = mock_sr_client_class.return_value
        registry_client.get_schema.return_value.schema_type = "JSON"
        registry_client.get_schema_versions.return_value = [
            SimpleNamespace(subject="shared-one", version=1),
            SimpleNamespace(subject="shared-two", version=2),
        ]
        deserializer = ConfluentRegistryDeserializer({})
        deserializer.json_deserializer = MagicMock(return_value={"status": "paid"})

        result = deserializer.deserialize_with_metadata(
            b"\x00\x00\x00\x00\x1b{}",
            "orders",
            MessageField.VALUE,
        )

        self.assertEqual({"status": "paid"}, result.content)
        self.assertIsNone(result.schema)

    @patch("kaskade.deserializers.confluent.SchemaRegistryClient")
    def test_registry_metadata_lookup_failure_does_not_fail_deserialization(
        self, mock_sr_client_class
    ):
        registry_client = mock_sr_client_class.return_value
        registry_client.get_schema.return_value.schema_type = "JSON"
        registry_client.get_schema_versions.side_effect = OSError("registry unavailable")
        deserializer = ConfluentRegistryDeserializer({})
        deserializer.json_deserializer = MagicMock(return_value={"status": "paid"})

        with self.assertLogs("kaskade", level="WARNING"):
            result = deserializer.deserialize_with_metadata(
                b"\x00\x00\x00\x00\x1b{}",
                "orders",
                MessageField.VALUE,
            )

        self.assertEqual({"status": "paid"}, result.content)
        self.assertIsNone(result.schema)

    def test_protobuf_deserialization(self):
        deserializer = ProtobufDeserializer({"descriptor": self.descriptor_path, "value": "User"})

        user = User()
        user.name = "my name"

        result = deserializer.deserialize(user.SerializeToString(), "", MessageField.VALUE)
        self.assertEqual({"name": user.name}, result)

    def test_protobuf_deserialization_with_magic_byte(self):
        deserializer = ProtobufDeserializer(
            {
                "descriptor": self.descriptor_path,
                "value": "User",
                "framing": "confluent",
            }
        )

        user = User()
        user.name = "my name"

        result = deserializer.deserialize(
            b"\x00\x00\x00\x00\x00\x00" + user.SerializeToString(), "", MessageField.VALUE
        )
        self.assertEqual({"name": user.name}, result)

    def test_protobuf_deserialization_with_apicurio_framing(self):
        deserializer = ProtobufDeserializer(
            {
                "descriptor": self.descriptor_path,
                "value": "User",
                "framing": "apicurio",
            }
        )
        user = User(name="my name")
        payload = apicurio_type_ref("User") + user.SerializeToString()

        result = deserializer.deserialize(
            struct.pack(">bI", 0, 42) + payload,
            "orders",
            MessageField.VALUE,
        )

        self.assertEqual({"name": user.name}, result)

    def test_protobuf_raw_framing_does_not_infer_confluent_header(self):
        user = User(name="my name")
        payload = b"\x00\x00\x00\x00\x01\x00" + user.SerializeToString()
        deserializer = ProtobufDeserializer({"descriptor": self.descriptor_path, "value": "User"})

        with self.assertRaises(DecodeError):
            deserializer.deserialize(payload, "orders", MessageField.VALUE)

    def test_protobuf_framing_can_differ_between_key_and_value(self):
        deserializer = ProtobufDeserializer(
            {
                "descriptor": self.descriptor_path,
                "key": "User",
                "value": "User",
                "framing": "confluent",
                "key.framing": "raw",
            }
        )
        user = User(name="my name")

        self.assertEqual(
            {"name": user.name},
            deserializer.deserialize(user.SerializeToString(), "orders", MessageField.KEY),
        )
        self.assertEqual(
            {"name": user.name},
            deserializer.deserialize(
                b"\x00\x00\x00\x00\x01\x00" + user.SerializeToString(),
                "orders",
                MessageField.VALUE,
            ),
        )

    def test_protobuf_reuses_one_confluent_deserializer_per_message_class(self):
        descriptor = FileDescriptorProto()
        descriptor.CopyFrom(PROTOBUF_DESCRIPTOR)
        descriptor.message_type.add(name="Account").field.add(
            name="id",
            number=1,
            label=FieldDescriptorProto.LABEL_OPTIONAL,
            type=FieldDescriptorProto.TYPE_STRING,
        )
        pool = DescriptorPool()
        pool.Add(descriptor)
        account_class = GetMessageClass(pool.FindMessageTypeByName("Account"))
        framing = b"\x00\x00\x00\x00\x01\x00"
        with tempfile.TemporaryDirectory() as directory:
            descriptor_path = Path(directory) / "models.desc"
            descriptor_path.write_bytes(FileDescriptorSet(file=[descriptor]).SerializeToString())
            deserializer = ProtobufDeserializer(
                {
                    "descriptor": str(descriptor_path),
                    "key": "User",
                    "value": "Account",
                    "framing": "confluent",
                }
            )

            with patch(
                "kaskade.deserializers.local.ConfluentProtobufDeserializer",
                wraps=ConfluentProtobufDeserializer,
            ) as constructor:
                for number in range(3):
                    key = User(name=f"user {number}").SerializeToString()
                    value = account_class(id=f"account {number}").SerializeToString()
                    self.assertEqual(
                        {"name": f"user {number}"},
                        deserializer.deserialize(framing + key, "orders", MessageField.KEY),
                    )
                    self.assertEqual(
                        {"id": f"account {number}"},
                        deserializer.deserialize(framing + value, "orders", MessageField.VALUE),
                    )

        self.assertEqual(
            ["User", "Account"],
            [call.args[0].DESCRIPTOR.name for call in constructor.call_args_list],
        )

    def test_avro_deserialization(self):
        expected_value = {"name": "Pedro Pascal"}
        deserializer = AvroDeserializer({"value": self.avro_path})
        encoded = py_to_avro(self.avro_path, expected_value)

        result = deserializer.deserialize(encoded, "", MessageField.VALUE)
        self.assertEqual(expected_value, result)

    def test_avro_normalizes_corrupt_payload_error(self):
        deserializer = AvroDeserializer({"value": self.avro_path})

        with self.assertRaises(DeserializationError) as raised:
            deserializer.deserialize(b"\xff", "orders", MessageField.VALUE)

        self.assertEqual("Truncated Avro payload", str(raised.exception))
        self.assertIsInstance(raised.exception.__cause__, EOFError)

    def test_avro_deserialization_with_magic_byte(self):
        expected_value = {"name": "Pedro Pascal"}
        deserializer = AvroDeserializer({"value": self.avro_path, "framing": "confluent"})
        encoded = py_to_avro(self.avro_path, expected_value)

        result = deserializer.deserialize(b"\x00\x00\x00\x00\x00" + encoded, "", MessageField.VALUE)

        self.assertEqual(expected_value, result)

    def test_avro_deserialization_with_apicurio_framing(self):
        expected_value = {"name": "Jonathan Rivers"}
        deserializer = AvroDeserializer({"value": self.avro_path, "framing": "apicurio"})
        encoded = py_to_avro(self.avro_path, expected_value)

        result = deserializer.deserialize(
            struct.pack(">bI", 0, 42) + encoded,
            "orders",
            MessageField.VALUE,
        )

        self.assertEqual(expected_value, result)

    def test_avro_framing_can_differ_between_key_and_value(self):
        expected_value = {"name": "Pedro Pascal"}
        encoded = py_to_avro(self.avro_path, expected_value)
        deserializer = AvroDeserializer(
            {
                "key": self.avro_path,
                "value": self.avro_path,
                "framing": "confluent",
                "key.framing": "raw",
            }
        )

        self.assertEqual(
            expected_value,
            deserializer.deserialize(encoded, "orders", MessageField.KEY),
        )
        self.assertEqual(
            expected_value,
            deserializer.deserialize(
                b"\x00\x00\x00\x00\x01" + encoded,
                "orders",
                MessageField.VALUE,
            ),
        )

    def test_avro_reads_each_schema_file_once(self):
        with tempfile.TemporaryDirectory() as directory:
            value_path = str(Path(directory) / "value.avsc")
            Path(value_path).write_text(json.dumps(AVRO_SCHEMA), encoding="utf-8")
            deserializer = AvroDeserializer({"key": self.avro_path, "value": value_path})

            with patch("kaskade.deserializers.local.load_schema", wraps=load_schema) as loader:
                for name in ["Pedro Pascal", "Jonathan Rivers", "Ana Gomez"]:
                    encoded = py_to_avro(self.avro_path, {"name": name})
                    for context in (MessageField.KEY, MessageField.VALUE):
                        self.assertEqual(
                            {"name": name},
                            deserializer.deserialize(encoded, "orders", context),
                        )

        self.assertEqual(
            [self.avro_path, value_path],
            [call.args[0] for call in loader.call_args_list],
        )

    def test_raw_avro_starting_with_zero_is_not_mistaken_for_framing(self):
        schema = {
            "name": "Sample",
            "type": "record",
            "fields": [
                {"name": "count", "type": "int"},
                {"name": "description", "type": "string"},
            ],
        }
        expected_value = {"count": 0, "description": "long enough payload"}
        with tempfile.TemporaryDirectory() as directory:
            schema_path = Path(directory) / "sample.avsc"
            schema_path.write_text(json.dumps(schema), encoding="utf-8")
            encoded = py_to_avro(str(schema_path), expected_value)

            self.assertEqual(0, encoded[0])
            self.assertGreater(len(encoded), 5)
            result = AvroDeserializer({"value": str(schema_path)}).deserialize(
                encoded,
                "",
                MessageField.VALUE,
            )

        self.assertEqual(expected_value, result)


if __name__ == "__main__":
    unittest.main()
