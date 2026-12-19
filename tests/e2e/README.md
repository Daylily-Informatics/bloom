# Browser sign-in fixtures

These cases use an existing, authorized test identity. Provide the exact HTTPS
service origin in `BLOOM_BASE_URL`. The test runner receives `E2E_USER_EMAIL`
and `E2E_USER_PASSWORD` through its private environment. Keep passwords out of
the checkout and reports. The fixture does not provision a user, set a password
or grant permissions. Login and logout use the configured identity provider.
