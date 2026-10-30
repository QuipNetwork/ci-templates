module gitlab.com/quip.network/assets-api

go 1.26.4

require (
	golang.org/x/time v0.15.0
	gopkg.in/yaml.v3 v3.0.1
	modernc.org/sqlite v1.52.0
)

require github.com/example/local v0.0.0

require (
	github.com/example/localtoo v1.0.0 // indirect
	github.com/google/uuid v1.6.0 // indirect
)

replace github.com/example/local => ../local

replace (
	github.com/example/localtoo => ./vendor/localtoo
)
