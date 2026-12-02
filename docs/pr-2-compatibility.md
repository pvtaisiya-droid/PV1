# Проверка PR №2 перед слиянием

02.12.2026. Проверено объединение `main` (`2d67befee94881e9258e9ee74278f18247f00f75`)
и `publish/merged-pv1-20261118` (`8c76ed4609c44b81c0752d5a06425398d46e7554`)
с усиленным тестом миграции и исправленной эксплуатационной инструкцией.
Работа выполнена в отдельном worktree `.tmp-pv1-pr2` рядом с основной копией PV1.
Исходная копия, прежний worktree `.tmp-pv1-merge`, рабочая БД, UAT на E: и
реальные настройки подключения не изменялись. Старые документы аудита,
упомянутые в AGENTS.md, отсутствуют; их содержание не реконструировалось.

## Результат

**9 passed, 79.03 с** одним ограниченным запуском на итоговом коде.
Неудачных тестовых запусков в этой проверке не было. Единственная Alembic head —
`20261117_0037`. `git diff --check` выполнен без замечаний.

`0037` объединяет истории `20261112_0030` (регистрация/НЯ) и `20261112_0036`
(R3/AS2). Пустой upgrade merge revision корректен: сначала выполняются
недостающие миграции родительской ветви. Проверены оба настоящих обновления
до head, без stamp или изменения прежних миграций.

Усиленный тест создаёт по два связанных случая, сообщения, пациента и документа.
Для 0030 дополнительно сохраняются контакт, маршруты и связи документов;
для 0036 — пользователь, неизменяемые ревизии, XML-артефакты, задания и попытки
с неизвестным результатом и запретом отправки. Проверены все прежние поля/строки,
контрольная сумма файла, FK, SQLite integrity, соответствие моделям и ограничения
неизменяемости. Синтетический XML этой миграционной фикстуры не объявлен валидным ICSR.

Остальные семь сценариев проверили:

- R3 и короткую карточку НЯ с сохранением исходного XML и прежней ревизии;
- регистрацию с несколькими направлениями и общими документами без дублирования;
- синхронизацию карточек и отказ устаревшей записи;
- смешанный пакет R2/R3 (сначала R3), раздельные случаи и вложения;
- экспорт/скачивание/follow-up, права и отказ при ошибке фиксации;
- отключённый rzn_test, назначение артефакта, неизвестный ACK без признания успеха,
  экран профиля, один локальный движок и отказ неполному backup;
- копирование committed WAL, включение новых средств запуска и восстановление
  из копии после недоступности оригиналов, исключение `.env` и журналов.

## Команда текущего запуска

Из корня отдельного worktree; используются существующие интерпретаторы PV1.
Для повторения нужен новый basetemp-каталог. Зависимости не переустанавливались.

```powershell
New-Item -ItemType Directory -Force .tmp-check/guard | Out-Null
Copy-Item tests/recovery_network_guard.py .tmp-check/guard/sitecustomize.py
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
$env:PYTHONPATH=Join-Path (Get-Location) '.tmp-check/guard'
$env:PV_TEST_NETWORK_AUDIT=Join-Path (Get-Location) '.tmp-check/network-denials.txt'
$env:DATABASE_URL='sqlite:///'+((Join-Path (Get-Location) '.tmp-check/unused.db') -replace '\\','/')
$env:PV_STORAGE_ROOT=Join-Path (Get-Location) '.tmp-check/storage'
$env:PV_AS2_ENGINE_PYTHON=(Resolve-Path '..\PV1\.tools\as2-venv\Scripts\python.exe').Path
& '..\PV1\.venv\Scripts\python.exe' -m pytest -q -x tests/test_merge_workflows.py::test_upgrade_from_either_history_preserves_existing_case tests/test_merge_workflows.py::test_r3_short_card_updates_canonical_facts_without_rewriting_revision tests/test_ae_card.py::test_shared_registration_hands_off_one_case_with_multiple_routes tests/test_ae_card.py::test_case_changes_sync_back_and_stale_message_is_rejected 'tests/test_merge_workflows.py::test_mixed_r2_r3_package_keeps_unprocessed_case_until_both_are_confirmed[True]' tests/test_r3_export.py::test_protected_form_snapshot_download_followup_and_rollback tests/test_rzn_profile.py::test_external_artifact_unknown_ack_monitor_and_backup_rejection tests/test_backup_snapshot.py::test_restore_uses_only_copy_preserves_wal_and_untracked_sources --basetemp .tmp-check/f1
& '..\PV1\.venv\Scripts\python.exe' -m alembic heads
git diff --check
```

Изоляция установлена до импорта приложения; фикстуры создают отдельные базы и
хранилища. Guard запрещает не-loopback обращения в том числе дочерним процессам;
попыток таких обращений не зарегистрировано. Полный pytest, прошлые этапы и
длительные AS2-репетиции не запускались.

## Исправления и поставка

Перенесены только усиление `tests/test_merge_workflows.py` и исправление команды
в `docs/backup-restore.md`: для объединённой версии нужен upgrade до **0037**,
а не остановка на 0036. Бизнес-код и миграции исправлений не потребовали.
Main включён в ветку без конфликтов, обе стороны сохранены. Старый локальный
незавершённый merge не использовался для слепого коммита всего индекса.

Перед отправкой проверяются итоговый diff/индекс и все новые относительно main
объекты истории. Совпадения по password/token разобраны: выражение кода,
пример пути, описание отсутствующего пароля и прежние синтетические пароли
из тестов, уже находящиеся в main. Действующие ключи, настройки подключения,
базы, рабочие XML/ответы и временные файлы в поставку не включаются.

Ранее в `.tmp-pv1-merge` были успешны 2 миграционных сценария (24.42 с) и 7
пользовательских (51.51 с); это отдельные исторические результаты. Текущий
результат выше получен заново после переноса исправлений в ветку PR.

Это целевая совместимость, не полный аудит 138 файлов или всех прав/форм.
Внешняя отправка по умолчанию отключена; неизвестный ACK не подтверждает приём
или публикацию. Совместимость с реальным РЗН и обновление реальной рабочей БД
не проверялись. Перед обновлением нужен согласованный offline-backup;
откат выполняется восстановлением копии, а не запрещённым downgrade 0037.
