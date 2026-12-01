# SimulationRunRequest

A request to start or stop a simulation run. The server carries it out within a few seconds; read it again until it is no longer 'pending'.

## Properties

| Name                   | Type                                      | Description                                                                                                                                                                                                                                                 | Notes      |
| ---------------------- | ----------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------- |
| **request_id**         | **str**                                   | The request.                                                                                                                                                                                                                                                |
| **simulation_id**      | **str**                                   | The simulation named in the request.                                                                                                                                                                                                                        |
| **data_simulation_id** | **str**                                   | The simulation the request was recorded on, which holds the runs: the named simulation (always, for a start), or the parent it was saved as equivalent to (its parentSimRef) when both have the same owner and the named simulation has never been started. |
| **kind**               | [**RunRequestKind**](RunRequestKind.md)   | Start or stop.                                                                                                                                                                                                                                              |
| **state**              | [**RunRequestState**](RunRequestState.md) | Where the request stands.                                                                                                                                                                                                                                   |
| **run_id**             | **str**                                   | For an accepted start, the run it created; for a stop, the run to stop. Otherwise null.                                                                                                                                                                     | [optional] |
| **problem**            | [**Problem**](Problem.md)                 | Why the request was rejected (&#39;simulation-running&#39;, &#39;too-many-jobs&#39;, &#39;wrong-site&#39;, &#39;not-found&#39;, ...); null unless the state is &#39;rejected&#39;.                                                                          | [optional] |
| **requested_at**       | **datetime**                              | When the request was recorded.                                                                                                                                                                                                                              | [optional] |
| **processed_at**       | **datetime**                              | When the server carried it out; null while it is pending.                                                                                                                                                                                                   | [optional] |

## Example

```python
from pyvcell._internal.api.vcell_client.models.simulation_run_request import SimulationRunRequest

# TODO update the JSON string below
json = "{}"
# create an instance of SimulationRunRequest from a JSON string
simulation_run_request_instance = SimulationRunRequest.from_json(json)
# print the JSON string representation of the object
print(SimulationRunRequest.to_json())

# convert the object into a dict
simulation_run_request_dict = simulation_run_request_instance.to_dict()
# create an instance of SimulationRunRequest from a dict
simulation_run_request_from_dict = SimulationRunRequest.from_dict(simulation_run_request_dict)
```

[[Back to Model list]](../README.md#documentation-for-models) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to README]](../README.md)
