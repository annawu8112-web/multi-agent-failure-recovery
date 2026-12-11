"""Schema validation used by the runtime backend (standard library only)."""
def validate(value,schema):
    kind=schema['type']
    types={'object':dict,'array':list,'string':str,'integer':int,'boolean':bool}
    if type(value) is not types[kind]:raise ValueError('Schema type mismatch: '+kind)
    if kind=='object':
        if set(value)!=set(schema['required']):raise ValueError('Schema keys mismatch')
        for key,item in value.items():validate(item,schema['properties'][key])
    if kind=='array':
        for item in value:validate(item,schema['items'])
