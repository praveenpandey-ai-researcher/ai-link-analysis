# Screenshots and logs

## API documentation (live `/docs`)

The endpoint with its request examples:

![Swagger UI](swagger-ui.png)

The documented success response:

![Success response schema](success-response-schema.png)

The documented error responses: 400 `blocked_address` and 422 `invalid_url`, with
502 below them:

![Error responses](error-responses.png)

The response models, with extra fields forbidden:

![Response models](response-models.png)

## Logs from the running service

- [../logs/live_requests.log](../logs/live_requests.log): real requests against the
  Render deployment. It includes successful analyses of Tartine Bakery and Blue
  Bottle Coffee, a cloud metadata address blocked with 400, and a shorthand loopback
  IP and an `ftp://` URL rejected with 422.
- [../logs/test_run.log](../logs/test_run.log): the full test suite, 127 passed.
- [../sample_response.json](../sample_response.json) and
  [../sample_response_small_business.json](../sample_response_small_business.json):
  complete real responses.
