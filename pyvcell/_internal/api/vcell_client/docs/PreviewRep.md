# PreviewRep

## Properties

| Name           | Type    | Description | Notes      |
| -------------- | ------- | ----------- | ---------- |
| **gif_base64** | **str** |             | [optional] |
| **width**      | **int** |             | [optional] |
| **height**     | **int** |             | [optional] |

## Example

```python
from pyvcell._internal.api.vcell_client.models.preview_rep import PreviewRep

# TODO update the JSON string below
json = "{}"
# create an instance of PreviewRep from a JSON string
preview_rep_instance = PreviewRep.from_json(json)
# print the JSON string representation of the object
print(PreviewRep.to_json())

# convert the object into a dict
preview_rep_dict = preview_rep_instance.to_dict()
# create an instance of PreviewRep from a dict
preview_rep_from_dict = PreviewRep.from_dict(preview_rep_dict)
```

[[Back to Model list]](../README.md#documentation-for-models) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to README]](../README.md)
