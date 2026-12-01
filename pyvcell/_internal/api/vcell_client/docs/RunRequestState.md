# RunRequestState

Where a run request stands: 'pending' until the server carries it out (within a few seconds); then 'accepted', 'rejected' (with a problem saying why) or, for a start that a stop overtook while it was pending, 'cancelled'; 'unknown' for a stored state this server version does not know. A client must accept values it does not know.

## Enum

- `PENDING` (value: `'pending'`)

- `ACCEPTED` (value: `'accepted'`)

- `REJECTED` (value: `'rejected'`)

- `CANCELLED` (value: `'cancelled'`)

- `UNKNOWN` (value: `'unknown'`)

[[Back to Model list]](../README.md#documentation-for-models) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to README]](../README.md)
