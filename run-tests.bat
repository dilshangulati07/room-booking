@echo off
cd /d "%~dp0"
echo Running the room_booking tests in a fresh database. This takes a few minutes...
docker compose up -d db
docker compose run --rm odoo odoo -d rb_test_%RANDOM% -i room_booking --test-tags /room_booking --stop-after-init --db_host db --db_user odoo --db_password odoo > test-results.txt 2>&1
echo.
findstr /i /c:"ERROR" /c:"FAIL" /c:"tests" /c:"Ran " test-results.txt
echo.
echo Full log saved in test-results.txt.
pause
