# SimulationState

The state of a simulation's latest run, aggregated over its jobs: 'never-ran' when there is no run; otherwise the highest job state in the order dispatched < waiting < queued < running < completed < failed < stopped, except that an end state (completed, failed, stopped) counts as 'running' while another job is still active. A client must accept values it does not know.

## Enum

- `NEVER_MINUS_RAN` (value: `'never-ran'`)

- `WAITING` (value: `'waiting'`)

- `QUEUED` (value: `'queued'`)

- `DISPATCHED` (value: `'dispatched'`)

- `RUNNING` (value: `'running'`)

- `COMPLETED` (value: `'completed'`)

- `STOPPED` (value: `'stopped'`)

- `FAILED` (value: `'failed'`)

[[Back to Model list]](../README.md#documentation-for-models) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to README]](../README.md)
