#!/usr/bin/env bash

ROOT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && cd .. && pwd )"

echo "ROOT_DIR: ${ROOT_DIR}"

openapi-generator validate -i ${ROOT_DIR}/scripts/openapi.yaml --recommend
if [ $? -ne 0 ]; then
    echo "openapi.yaml is not valid"
    exit 1
fi

openapi-generator generate \
    -g python \
    -i ${ROOT_DIR}/scripts/openapi.yaml \
    -o ${ROOT_DIR} \
    -c ${ROOT_DIR}/scripts/openapi_config.yaml \
    --schema-mappings Float64=float,Float64OrNull=float \
    --import-mappings Float64=float,Float64OrNull=float

# Float64 / Float64OrNull (a number, or "NaN"/"Infinity"/"-Infinity", or null) are mapped onto float above;
# pydantic reads the strings as nan/inf. float refuses null, so make every Float64OrNull property Optional.
python3 ${ROOT_DIR}/scripts/float64-nullable-fix.py \
    ${ROOT_DIR}/scripts/openapi.yaml ${ROOT_DIR}/pyvcell/_internal/api/vcell_client/models || exit 1

# Apply post-generation fixes for known code-generator bugs
${ROOT_DIR}/scripts/python-fix.sh
