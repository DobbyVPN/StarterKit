# Мониторинг StarterKit

Модуль проверяет VPN-подключения через `dobby-cli` и сообщает о сбоях и восстановлении в Telegram. По умолчанию он выключен. Примеры содержат вымышленные данные.

Контейнер запускается вне проверяемого сервера. Он сравнивает прямой выход в интернет с выходом через VPN. Две неудачные проверки подряд открывают инцидент, две успешные подтверждают восстановление. После первой успешной проверки бот сохраняет предупреждение о сбое VPN, внешнего IP или определения страны. После второй подряд отправляет отдельное сообщение о восстановлении. Ошибки выбора профиля учитываются отдельно. Сбой одного профиля не означает, что весь сервер недоступен.

## Проверка внешнего IP

Оба примера Compose добавляют к `CONTROL_URL` резервный `CONTROL_BACKUP_URL` (https://checkip.amazonaws.com/). Пустое значение отключает резерв. Выбирайте разных операторов с одинаковым семейством IP. Оба видят адреса проверяющего и выхода VPN. Проверки используют общий системный DNS, поэтому сбой резолвера может затронуть оба сервиса.

На DNS отводятся две попытки по одной секунде. Для проверки внешнего IP повтором управляет сама проба. Она делает второй запрос только при временной ошибке или таймауте. Если повтор помог, результат проверки учитывается как обычно. При включённых замерах времени первая ошибка через VPN остаётся в статистике DNS. Счётчик показывает число проб с ошибкой хотя бы одной попытки.

После подтверждения подключения проба ждёт 0,5 с. Если оба сервиса IP и сервис определения страны одновременно вернули ошибку DNS или таймаут DNS, проба ждёт ещё 1 с и один раз повторяет весь замер в том же туннеле. Для каждого запроса сохраняется лимит в две попытки DNS по одной секунде. Если хотя бы один сервис ответил или ошибка возникла на другом этапе, дополнительного замера нет.

При включённых замерах времени в /monitor после первого такого повтора видны количество повторов за сутки и число успешных проверок VPN при повторе. Время до первого успешного разрешения имени измеряется с начала первой серии запросов через VPN, включая секунду ожидания. Начальная пауза 0,5 с и время последующего HTTPS-ответа в этот показатель не входят. Повторы без ответа DNS не входят в среднее. Поле dns_retry_ms отсутствует без повтора, 0 означает отсутствие зарегистрированного ответа. Сначала обновите бот, затем контейнер проверки.

До подключения, через VPN и после остановки запросы идут параллельно к двум сервисам, до 6 секунд на серию запросов. Достаточно одной полной серии от одного сервиса при стабильном прямом адресе. Несовпадение выхода, смена прямого IP или сбой запуска не скрываются успешным ответом второго сервиса. В отчёт попадают этап и категория сбоя каждого сервиса. При повторе учитывается его результат, а исходная ошибка DNS сохраняется в счётчике. Изменение прямого IP имеет приоритет. При недоступности обоих сервисов результат VPN неизвестен.

Сначала обновите обработчик, затем пробы. Старые записи читаются без уточнения причины. Время в карточке относится к замерам (МСК). При обновлении той же карточки Telegram сохраняет исходное время сообщения. Восстановление проверки IP и успешность подключений считаются отдельно.

## Последовательная проверка

Один контейнер проверяет все профили одной подписки по очереди. Вместо шага 3 ниже используйте [Compose для очереди](sequence.compose.yml).

При 128 и более открытых дескрипторах после круга монитор проверяет, что туннель отключён и очистка завершена, затем перезапускает только свой VPN-процесс.

Лимит VPN-контейнера — 256 МиБ без подкачки. Временные каталоги входят в лимит. После каждой проверки помощник очищает свои журналы размером от 1 МиБ, если они не заняты. На диске остаются результаты за последний час, до 128 на поток.

- Скопируйте [пример для четырёх Outline и двух Xray](sequence.example.json) вне Git. Укажите SHA-256 файла TOML, все профили **в порядке CLI**, их точные описания и ожидаемые IP выхода. Имена потоков должны быть уникальны, описания уникальны внутри протокола.
- Задайте `SEQUENCE_CONFIG` (путь к JSON), `SERVICE_PROFILE` (TOML) и `REPORT_DIR` (отдельный каталог `inbox/<узел>` для всей очереди). Один каталог обслуживает только один контейнер. В `route.json` перечислите каждый поток с тем же периодом и заново подтвердите маршрут.
- `CHECK_SECONDS` задаёт период полного круга. Если круг длится дольше, следующий начнётся через секунду после завершения. Подберите период с запасом на тайм-ауты.

При несовпадении списка профилей подключения блокируются. При ошибке запуска `RUNTIME_FAILED` очередь продолжает работу без перезапуска, только если та же сессия завершила очистку, нет активного туннеля, восстановления или отложенного подключения и вернулся исходный IP. Ошибка учитывается как сбой проверки. При ошибке очистки или неподтверждённом возврате прямого выхода контейнер завершается после паузы. После перезапуска очередь продолжится со следующего профиля. Для параллельных проверок оставьте отдельные контейнеры.

## Настройка одного подключения

1. Подготовьте локальный Linux-образ с совместимыми версиями CLI и backend, Python 3.11+, сертификатами, D-Bus и systemd-resolved. Зависимости перечислены в [Dockerfile](Dockerfile) и [start.sh](start.sh).
2. Скопируйте [пример окружения](edge-b.example.env) за пределы репозитория. Укажите служебный TOML, DNS, отдельную контрольную HTTPS-страницу, которая возвращает только IP клиента, и ожидаемый адрес выхода VPN. Он должен отличаться от прямого. Интервал по умолчанию — 120 секунд.
3. Используйте [Compose](compose.example.yml) с [настройками профиля](edge-b.override.yml). Сверьте индекс, уникальное описание и SHA-256 конфигурации. После изменения подписки повторите сверку. Для каждого потока задайте собственный каталог отчётов в `inbox/<узел>/<поток>`.
4. Создайте `data/monitor/route.json` по [примеру](edge-b.example.json). Укажите ID владельца, бота и группы. Явно задайте поле `topic`. Согласуйте имя потока и период с контейнером. Подключите [worker.example.yml](worker.example.yml) к основному Compose. Для отчётов нужен каталог `inbox`, для состояния — постоянный каталог `state`.
   Флаг DOBBY_MONITOR_ENABLED нужен боту, обработчику и планировщику. Планировщику не нужны отчёты, состояние или маршрут.
5. Владелец подтверждает маршрут в личном чате с ботом.

| Назначение | Поле в route.json | Команда |
|---|---|---|
| Закрытая группа или супергруппа без тем и публичного имени | `"topic": null` | `/monitor_on <chat_id>` |
| Конкретная тема форума | `"topic": 42` (замените на ID темы больше 1) | `/monitor_on <chat_id> 42` |

Используйте отрицательный ID группы. Ноль и пропуск поля запрещены. Бот проверяет назначение перед отправкой и редактированием. При ошибке темы в общий чат ничего не уходит. После смены ID или режима подтвердите маршрут заново. Для отключения отправьте `/monitor_off`. После каждой успешной команды `/monitor_on` обработчик при первом запуске отправляет «Мониторинг подключён» в подтверждённую группу или тему. Карточка показывает последние результаты VPN или сообщает, что проверок пока нет. Перезапуск обработчика с сохранённым состоянием не повторяет сообщение. Для уже подключённых чатов карточка появится только после новой команды. Отдельно проверьте уведомления о сбое и восстановлении.

Если Telegram превратит закрытую группу в супергруппу, бот проверит смену ID при очередном опросе (раз в 10 минут) и напишет владельцу в личку не чаще раза в сутки. Проверьте новый ID и отправьте боту в личку `/monitor_on НОВЫЙ_ID`. Владелец бота должен управлять группой, а у бота должно быть право отправки сообщений. Поддерживается только закрытая супергруппа без тем. До подтверждения уведомления в неё не поступят. Исходный файл маршрута сохраняется, подтверждённый ID хранится в Redis. После сброса Redis повторите подтверждение.

## Ограничения

- Запускайте проверку только в изолированном контейнере с TUN и NET_ADMIN. Не используйте сеть хоста, привилегированный режим или Docker socket. Монтируйте служебный профиль только для чтения. Не передавайте контейнеру токен бота.
- Храните реальные конфигурации и секреты вне Git и контекста сборки. В уведомлениях используйте обезличенные названия узлов.
- [Внешняя проверка HTTPS](https.example.yml) подключается отдельно. При остановке самого наблюдателя уведомления могут не дойти.

## Локальные тесты

Из корня репозитория выполните

```sh
PYTHONPATH=bot:monitoring python3 -B -m unittest discover -s monitoring
sh -n monitoring/start.sh
```

[Тесты Telegram](../bot/tests/dobby/test_monitor_topic.py) требуют окружения бота. Реальный туннель и доставку сообщений проверяют отдельно.

## Качество VPN и состояние бота

Сначала обновите обработчик, затем контейнер проверки. Флаг `DOBBY_PROBE_TIMING=1` в контейнере проверки добавляет к отчёту три числа. Это время запуска профиля командой start до подтверждения, длительность всей проверки IP через туннель (включая ожидание обоих сервисов) в миллисекундах и признак ошибки DNS хотя бы у одной цели внутри туннеля. Дополнительных запросов нет. Время проверки IP включает запуск помощников и TLS. Для отката сначала отключите флаг и дождитесь обработки новых записей старым форматом.

Владелец видит в /monitor долю успешных проб по всем профилям за последние 60 и 1440 минут. История копится с установки обработчика, точность окна — минута. Учитываются успешные подключения, отказы и неверный выход. Неопределённые результаты показаны отдельно, пропуски не заполняются. Средние значения относятся к успешным замерам за час. Ошибка DNS учитывается даже при успехе резерва. После трёх успешных, но медленных проверок профиля подряд (запуск от 10 с или проверка IP от 4,5 с) в подтверждённую группу приходит предупреждение. Восстановление требует двух замеров ниже 8 и 3,5 с соответственно. Задержка может быть вызвана контрольным сервисом.

Для дополнительной сводки включите `DOBBY_MONITOR_HEALTH=1`, `DOBBY_MONITOR_ENABLED=1` и `DOBBY_OPERATIONS_ALERTS=1` у бота и обработчика. Для планировщика достаточно `DOBBY_MONITOR_ENABLED=1`. Используйте один экземпляр бота на комплект служб. Сервер VPN не требует изменений или SSH.

- Время выдачи измеряется от создания текущей подписки до обнаружения доступной ссылки. В Redis за сутки остаются только длительность, случайная метка и время события. Счётчик ошибок выгрузки отражает число неудачных попыток за сутки. Числа принятых Telegram и неподтверждённых уведомлений накопительные и не доказывают прочтение.
- При задержке бот уточняет в личной карточке владельца, сколько ожидающих ссылок из последней успешной выгрузки не открылось спустя две минуты. Нужна свежая проверка после выгрузки. Причина на стороне провайдера неизвестна. Отдельно видны оплаченные продления без подтверждения доступа более минуты.
- CPU и память читаются из /proc/stat и /proc/meminfo среды бота. Диск измеряется для /opt/remnashop/data. Сверьте область видимости с хостом. Порог памяти по MemAvailable — 85% занято, CPU и диска — 90%. Предупреждение владельцу после трёх минут, восстановление после двух замеров на пять процентных пунктов ниже порога или лучше. Пропуски не подтверждают восстановление.
- PostgreSQL проверяется запросом SELECT 1, Redis командой PING. Через минуту сбоя бот пытается предупредить владельца. Состояние предупреждения о Redis хранится в процессе и теряется при перезапуске. При полном отключении VDS или отсутствии связи с Telegram уведомление может не дойти.

## Optional service memory breakdown on the bot host

Enable the existing health dashboard first. This extension targets a Linux bot host with systemd, Python 3, rootful Docker and cgroup v2. It also works when Docker uses the cgroupfs driver. No changes are needed on the VPN provider's servers.

The host timer runs a short local command every 30 seconds. It uses Docker's local socket to list running container IDs and two Compose labels, reads cgroup counters, and publishes only fixed categories, byte totals and a timestamp. The bot only needs the snapshot directory mounted read-only. Never mount the Docker socket in the bot, worker or probe. Install the script and service files as root-owned files from a trusted checkout. Access to the Docker socket is privileged.

1. Find the seller and probe Compose project names with `docker compose ls`. Set `SELLER_PROJECT` and `PROBE_PROJECT` in `/etc/starterkit-memory.conf`, one assignment per line. Use the actual project names, not container names. For a remote probe, set `PROBE_PROJECT` to an unused name. Only local containers are counted.
2. On the bot host, from the repository root, run

   ```sh
   install -D -m 0644 monitoring/service_memory.py /usr/local/libexec/starterkit-memory.py
   install -m 0644 monitoring/starterkit-memory.service monitoring/starterkit-memory.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl start starterkit-memory.service
   systemctl enable --now starterkit-memory.timer
   ```

3. Merge these entries into the existing bot service. Keep existing volumes and environment settings.

   ```yaml
   services:
     remnashop:
       environment:
         DOBBY_SERVICE_MEMORY: "1"
       volumes:
         - /run/starterkit-memory:/run/starterkit-memory:ro
   ```

4. Recreate the bot and check `/monitor` as the owner. The dashboard flags missing or invalid snapshots and snapshots older than 90 seconds. To disable the feature remove the flag and mount, recreate the bot and run `systemctl disable --now starterkit-memory.timer`.

Host RAM usage is total minus available. Service estimates use memory.current minus inactive_file. The worker and scheduler are combined, as are the receipt services. Unrecognized containers are combined without exposing their identities. The estimated remainder includes system processes, kernel memory and differences in cache accounting. It is omitted if negative. Disk usage is filesystem space used on the data volume. Available space excludes reserved blocks, preserving the existing low-space alert threshold.

### Owner monitoring pages

In a private chat, open Monitoring from the owner's home or use `/monitor`.
Refresh and navigation edit the same message. The VPN page uses the last
probe time. A successful IP check is distinct from a confirmed VPN recovery.
With seller health enabled, the keys and host pages show queue, delivery and
resource details. The memory page requires the service memory report.

Optionally set `DOBBY_MONITOR_LABELS` on the bot to a JSON object mapping
stream names to short, public display names, e.g. `{"XRAY.a":"VLESS XHTTP"}`.
Keep credentials, endpoints and subscription data out of labels.

The worker retains active incidents and the latest 30 recoveries per monitored
node in the existing state volume. The bot retains the latest 30 operational
recoveries and active alerts in Redis. Both start at upgrade time. Redis
outages can only be recorded on recovery if the bot stayed running.
Notification edits do not create new incidents. The history is not a delivery
receipt, an audit log or a reconstruction of past Telegram messages.

### VPN incident messages

Deploy the bot before updating probes. A probe may add only the boolean
`direct: true` to an exit mismatch when the same observer saw the same
address before, during and after a stable check. This warns about a possible
bypass. In fixed mode other unexpected addresses remain unverified.
No addresses are stored. Use DOBBY_MONITOR_LABELS for public profile names.

The bot edits the initial alert, posts a new message when all profiles become
unavailable, reminds once after an hour of continuing VPN failure, and posts
recovery separately after two successful checks. Missing measurements never
confirm recovery. Profile selection errors prompt an inventory and subscription
check without inferring expiry.

Intermittent failures require at least ten conclusive attempts in the last
hour, at least three distinct failed runs and at least 20% failed attempts
per profile. IP mismatches and inconclusive checks do not count as outages.
Five consecutive good checks clear the instability warning.

New monitoring alerts in the configured room and operational alerts to the
owner allow forwarding subject to the chat's own restrictions. Existing
messages keep their original protection. Private account and receipt messages
retain their existing safeguards.

IP-check recovery counts fresh address observations across all VPN profiles
on the node. It does not confirm the expected exit or close a VPN incident.

### Dynamic IPv4 egress

Set `"exit": "dynamic"` per sequential profile or `EXPECTED_EXIT=dynamic`
for a single probe. Literal IPs keep strict matching. The old sequential
`cloudflare_warp` setting now means dynamic IPv4. **No WARP or provider
verification is performed.** Replace the old setting when upgrading.
Back up the sequence before changing it, and restore it with the old image
on rollback.

At least one IP service must observe the original IP, a different IP through
the verified tunnel, then the original IP again. Compare each service only
with itself. An unchanged IP on a complete path overrides a successful
fallback. Missing comparable evidence or a changed baseline cannot establish
recovery. Only sampled HTTPS requests are checked.

### Optional non-Russian exit check

Upgrade the bot first. Set `"exit": "dynamic_non_ru"` on individual sequential
IPv4 profiles, or `EXPECTED_EXIT=dynamic_non_ru` for one probe. Keep the
previous configuration for rollback. Other modes retain their existing policy.

In addition to the complete IP change and restoration check, the active
tunnel makes one parallel HTTPS request to https://www.cloudflare.com/cdn-cgi/trace.
Cloudflare sees the source IP of this test request. The probe reads its IP
and ISO country code (loc), ignores WARP status and never stores the trace or
addresses. The country describes this sampled route only. It is an estimate,
not proof of physical location or the path to every destination.

RU triggers an unexpected exit incident. A missing or unrecognized country
is inconclusive, cannot clear an existing VPN incident and is reported as a
diagnostic failure. Direct path evidence retains priority. Two successful
checks are required for recovery.

For dynamic_non_ru, update the bot before updating probes. Older consumers
reject reports with unknown fields. The optional non_ru object records the
ISO country code (null when unavailable), the IP comparison (changed, same
or unknown) and the post-disconnect comparison (restored, changed or unknown).
Only comparisons against a stable baseline can confirm the IP change.
Telegram shows the expected policy, observed results and distinct sampled
countries on full recovery. Legacy reports do not supply these details.
Roll back the probe first if needed.

### Profile diagnostics and history

Deploy the bot reader first, then the probe. Roll back in reverse order.
Sequential reports share a cycle timestamp. The bot compares only observations
from that cycle. Incomplete cycles leave the remaining profiles unconfirmed.
The optional calls list holds at most ten short records (two before, up to
two sets of three through the tunnel, two after). The inbox limit is 2048 bytes.
Only known service aliases, phases, safe result codes and timings cross this
boundary. A local resolver stub does not identify the upstream server or path.
No additional network probes are required.

Open /monitor → VPN-подключения → По подключениям or Как проверяем.
Per-profile ratios include inconclusive attempts in the denominator. The
legacy aggregate excludes them. The 1h, 24h and 7d windows start accumulating
at upgrade. Each profile keeps up to 20,161 timestamped summaries for seven
days, counting a given error class at most once per sample. A successful
probe with a DNS retry is counted even if a different endpoint also worked.
Only successful timed checks contribute to mean connect time and median
request duration. The comparison baseline excludes the three triggering
samples. Timings include retries and parallel HTTPS checks and exclude the
initial 500 ms pause. The comparison reports probe latency, not bandwidth.

### Optional DNS egress diagnostics

Set `DOBBY_PROBE_DNS_PATH=1` on a dedicated Linux probe container with its
own network namespace. The default is off. No host networking, additional
capabilities or new DNS requests are required. If the existing sandbox
disallows packet sockets the probe continues without attribution.

The kernel filter accepts only outgoing IPv4 UDP/53 questions for
api.ipify.org, checkip.amazonaws.com and www.cloudflare.com to Quad9
(9.9.9.9) or Cloudflare (1.1.1.1). Only an event tag, time and interface
are consumed. No packet data is copied into userspace. A path is matched
by service and lookup attempt window. Repeated sends can use more than
one resolver. This identifies observed egress, not the answering resolver
or the cause of the failure. No matching evidence (including cached
lookups, unsupported transports or unknown interfaces) means unconfirmed.
The optional dns_paths array follows calls in order. Update the bot first.
