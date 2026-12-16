# Manual Testing

The unit and E2E suites check what a program can check. These smoke tests cover
what needs a person: a real terminal, readable screens, and the full flow
against Kafka. Run them once per release candidate with the built wheel. They
take about 30 minutes.

CI runs only on Linux, so run them on macOS.

Record the candidate commit, OS, terminal, and the result of each section. For a
failure, add the command and its sanitized output.

## 0. Setup

Install the candidate in isolation, so your own Kaskade stays untouched. Use the
newest Python that Kaskade supports (see `requires-python` in `pyproject.toml`);
a newer one may lack `confluent-kafka` wheels and fail to build it:

```bash
uv build --clear
pipx install --force --python "$(uv python find 3.15)" --suffix=-qa dist/kaskade-*.whl
alias kaskade=kaskade-qa
```

Keep your own settings out of the test:

```bash
qa_tmp="${TMPDIR:-/tmp}"
export QA="$(mktemp -d "${qa_tmp%/}/kaskade-qa.XXXXXX")"
export KASKADE_SETTINGS="$QA/settings.yaml" XDG_STATE_HOME="$QA/state"
```

Start and populate the [sandbox](DEVELOPMENT.md#sandbox):

```bash
docker compose --project-directory sandbox up -d
uv run python -m sandbox
```

Clean up at the end. pipx upgrades `kaskade-qa` from the wheel's path, so once
`uv build --clear` deletes that wheel, a leftover install makes
`pipx upgrade-all` fail:

```bash
docker compose --project-directory sandbox down -v
pipx uninstall kaskade-qa
rm -rf "$QA"
```

## 1. Command line

Each command must explain itself and reject bad input before opening the TUI.

```bash
kaskade --version
kaskade admin --help
kaskade consumer --help
kaskade producer --help
kaskade admin
kaskade admin --bootstrap-servers localhost:9092
kaskade producer -b localhost:9092 -t string --timeout consumer.poll=1
```

Expect:

- `--version` matches the candidate.
- Each `--help` lists only its own `--timeout` properties.
- `kaskade admin` without a broker says bootstrap servers are required.
- `--bootstrap-servers` is an unknown option.
- The producer rejects `consumer.poll` with `applies only to consumer`.

## 2. Admin

Admin must show the cluster and change topics safely.

```bash
kaskade admin -b localhost:9092
```

1. Check the topic list: partitions, replicas, records, and groups load after
   the names.
2. Press `?` for Help and `:` for Commands, then close each with `Esc`.
3. Press `/`, filter by `json`, and clear the filter with `Esc`.
4. Select a topic and press `d`. Check every tab in Topic Details.
5. Press `n` and create `qa-producer` with 3 partitions. It appears in the list.
6. Press `e` on `qa-producer`, raise it to 4 partitions, set Retention to
   `86400000`, and press `Ctrl+S`. Review Changes lists both changes; `Esc`
   returns to the form, and `Ctrl+S` twice applies them. Edit it again, clear
   Retention, and check that the review shows `Reset` to `Cluster default`.
7. Create `qa-delete`, then delete it with `Ctrl+D`; the dialog asks you to type
   the name.
8. Press `y` on a topic and paste: the topic name was copied.
9. In another terminal, commit offsets for `qa-group` on the `string` topic,
   then press `Ctrl+R`:

   ```bash
   docker compose --project-directory sandbox exec kafka kafka-console-consumer \
       --bootstrap-server localhost:9092 --topic string --group qa-group \
       --from-beginning --timeout-ms 5000 >/dev/null
   ```

10. Open `string` with `d` and go to Groups. Press `r`, choose Earliest, and
    press `Ctrl+S`: Review Reset shows each partition's committed offset and its
    earliest offset. `Esc` returns to the form; `Ctrl+S` twice applies the reset
    and reports every partition. Topic Details stays open and shows the new lag.
11. Run the command from step 9 again without `--timeout-ms`, and while it
    runs, press `r` and `Ctrl+S` on `qa-group`: Kaskade refuses with `Group Not
    Empty`. Stop the consumer, press `Ctrl+D`, and type `qa-group`: the group is
    deleted.
12. Restart with `--read-only`: Topic Details offers neither Reset Offsets nor
    Delete Group.

Keep `qa-producer` for section 4.

## 3. Consumer

The consumer must decode every format and keep records readable.

Primitive and JSON formats:

```bash
kaskade consumer -b localhost:9092 --earliest -t string
kaskade consumer -b localhost:9092 --earliest -k bytes -v bytes -t string --bytes encoding=hex
kaskade consumer -b localhost:9092 --earliest -k string -v string -t null
kaskade consumer -b localhost:9092 --earliest -k string -v integer -t integer
kaskade consumer -b localhost:9092 --earliest -k string -v long -t long
kaskade consumer -b localhost:9092 --earliest -k string -v float -t float
kaskade consumer -b localhost:9092 --earliest -k string -v double -t double
kaskade consumer -b localhost:9092 --earliest -k string -v boolean -t boolean
kaskade consumer -b localhost:9092 --earliest -k string -v json -t json
kaskade consumer -b localhost:9092 --earliest -k string -v json -t json-schema \
    --json framing=confluent
```

Registry formats and failures:

```bash
kaskade consumer -b localhost:9092 --earliest -t avro-schema -k string -v registry \
    --registry url=http://localhost:8081
kaskade consumer -b localhost:9092 --earliest -t protobuf-schema -k string -v registry \
    --registry url=http://localhost:8081
kaskade consumer -b localhost:9092 --earliest -t avro-schema-apicurio -k string -v registry \
    --registry provider=apicurio \
    --registry apicurio.registry.url=http://localhost:8082/apis/registry/v3
kaskade consumer -b localhost:9092 --earliest -t errors -k registry -v registry \
    --fallback encoding=hex --registry url=http://localhost:8081
```

In any of them:

1. Records show decoded keys and values, not raw bytes, except with
   `-k bytes -v bytes`, which shows hex. The `null` topic shows null key,
   value, and a `sandbox-null` header.
2. Press `Enter` for Record Details. Move with `n` and `N`, and check the Key,
   Value, and Headers tabs.
3. Press `y` to copy and `Ctrl+E` to export a record. The copy and the file are
   JSON.
4. Press `n` to consume more, `#` to change the chunk size, and `/` to filter.

In the `errors` topic, each malformed key, value, or header shows a warning and
falls back to hex, while the valid record decodes normally.

## 4. Producer

The producer must send exactly what you composed and claim delivery only after
the broker acknowledges it.

```bash
kaskade producer -b localhost:9092 -t qa-producer -v json
```

1. Go to **Headers**. In the empty row, type `trace` = `a`; a new empty row
   appears. Add a second `trace` with **Null** checked and `empty` with no
   value. Remove one with `Ctrl+D`. The order stays as entered, and a value
   without a name blocks `Ctrl+S`.
2. In **Key**, type `order-1`. In **Value**, type `{"status": ` and check the
   frame's subtitle: it reports invalid JSON in red, and the **Summary** lists
   the same problem as `Value: …`. Press `Ctrl+S`; nothing is produced and the
   Value editor keeps focus.
3. Finish the value: `{"status": "paid"}`. The **Summary** panel beside the
   composer shows `Ready to produce`, the topic, automatic partition, header
   count, serializers, and byte sizes. Press `F3` to hide and show it.
4. Press `Ctrl+S`. The subtitle shows `Producing…`, then
   `Delivered · Partition … · Offset … · …`. The draft stays.
5. Check **Null** on the Value and produce a tombstone.
6. Quit with `Ctrl+C` and read the records back:

   ```bash
   kaskade consumer -b localhost:9092 --earliest -t qa-producer -k string -v json
   ```

   Both records are there with the headers in order, and the second value is
   null.

Source file:

```bash
printf '%s' '{"headers": [{"key": "h", "value": null}], "key": {"content": "a"},
    "value": {"content": {"n": 1}}}' > "$QA/record.json"
kaskade producer -b localhost:9092 -t qa-producer -v json --source "$QA/record.json"
printf '%s' '[]' > "$QA/bad.json"
kaskade producer -b localhost:9092 -t qa-producer --source "$QA/bad.json"
```

Expect the draft to fill the Headers, Key, and Value tabs without producing, and
the bad file to fail with `a record document must be a JSON object`.

Schemas. Each sandbox `*-schema` topic has a `User` schema with one `name`
field. Produce `{"name": "Ada"}` to each topic, then read it back:

```bash
kaskade producer -b localhost:9092 -t avro-schema -v registry \
    --registry url=http://localhost:8081
kaskade producer -b localhost:9092 -t protobuf-schema -v registry \
    --registry url=http://localhost:8081
kaskade producer -b localhost:9092 -t json-schema-apicurio -v registry \
    --registry provider=apicurio \
    --registry apicurio.registry.url=http://localhost:8082/apis/registry/v3
kaskade producer -b localhost:9092 -t protobuf-schema-apicurio -v registry \
    --registry provider=apicurio \
    --registry apicurio.registry.url=http://localhost:8082/apis/registry/v3
kaskade consumer -b localhost:9092 --earliest -t avro-schema -k string -v registry \
    --registry url=http://localhost:8081
```

1. The Summary shows the subject or artifact `<topic>-value`, its version, and
   its schema ID. The editor highlights the JSON.
2. Type `{"name": 7}` in **Value**: the subtitle reports the mismatch by path
   and never shows `7`. Fix it and press `Ctrl+S`.
3. In the consumer, the new record decodes like the sandbox's records, with
   the same schema ID in Record Details. Copy its Value with `y`, paste it into
   the producer, and produce it again.
4. `-t qa-producer -v registry --registry url=http://localhost:8081` shows the
   registry's `Subject 'qa-producer-value' not found` error, and
   `--registry auto.register.schemas=true` without a schema file fails before
   the TUI opens.

Registration. Write a Protobuf user that imports an address, then register and
produce it in both registries:

```bash
mkdir -p "$QA/proto/common"
printf '%s\n' 'syntax = "proto3"; package qa; message Address { string city = 1; }' \
    > "$QA/proto/common/address.proto"
printf '%s\n' 'syntax = "proto3"; package qa; import "common/address.proto";' \
    'message User { string name = 1; Address address = 2; }' > "$QA/proto/user.proto"
kaskade producer -b localhost:9092 -t qa-registered -v registry \
    --registry url=http://localhost:8081 --registry auto.register.schemas=true \
    --protobuf source="$QA/proto/user.proto" --protobuf value=qa.User
kaskade producer -b localhost:9092 -t qa-registered -v registry \
    --registry provider=apicurio \
    --registry apicurio.registry.url=http://localhost:8082/apis/registry/v3 \
    --registry apicurio.registry.auto-register=true \
    --protobuf source="$QA/proto/user.proto" --protobuf value=qa.User
```

1. The Summary shows `qa-registered-value`, version 1, and its ID. Produce
   `{"name": "Ada", "address": {"city": "Quito"}}`.
2. Quit and run each command again: the version stays 1.
3. Both registries list `common/address.proto` as its own subject or artifact,
   and the consumer reads the records back with `-v registry`.
4. With `--protobuf descriptor=…` instead of `source=`, the Apicurio command
   fails before the TUI opens, asking for `--protobuf source=`.

Failures:

```bash
kaskade producer -b localhost:9092 -t qa-producer --idempotence --acks 1
kaskade producer -b localhost:9092 -t qa-producer --partition 99
kaskade producer -b localhost:9092 -t qa-missing --kafka allow.auto.create.topics=false
kaskade producer -b localhost:9092 -t qa-producer --kafka message.max.bytes=1000
```

1. The first command fails before the TUI opens, saying `acks` must be `all`.
2. In the second, `Ctrl+S` shows `Delivery Error`. The draft stays and you can
   press `Ctrl+S` again.
3. In the third, `Ctrl+S` shows `Topic Not Found` after about 30 seconds, never
   `Delivery Timeout`, and the topic is not created.
4. In the fourth, the Summary shows acks `all`, idempotence `false`, and
   compression `none`. Paste more than 1,000 characters into **Value** and press
   `Ctrl+S`: it fails with `Record Too Large`, naming `message.max.bytes`.
5. Run `docker compose --project-directory sandbox stop kafka`, then produce
   with `--timeout producer.delivery=5`. After about 5 seconds the subtitle
   shows `Delivery Timeout`. `Ctrl+C` exits within a few seconds. Start the
   broker again with `docker compose --project-directory sandbox start kafka`.
6. The log never contains record content:

   ```bash
   ! grep -r -e order-1 -e paid "$XDG_STATE_HOME/kaskade" && echo "no content logged"
   ```

## 5. Themes and terminals

Every screen must stay readable in every theme and at any width.

```bash
kaskade admin -b localhost:9092 --theme eva01
kaskade consumer -b localhost:9092 --earliest -t json -v json --theme ansi-dark
kaskade producer -b localhost:9092 -t qa-producer --theme textual-light
```

1. Text, borders, and the Footer are readable in each theme.
2. Narrow the terminal below 80 columns. Modals, Help, and Commands fill the
   width, and the producer tabs and editors still fit.
3. Inside tmux or Zellij, `Ctrl+S`, `Ctrl+C`, `?`, and `:` behave the same.
