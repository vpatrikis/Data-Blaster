# Contributing

Thanks for helping improve Data Blaster. Bug reports and focused pull requests
are welcome.

## Before opening an issue

- Include the Python version, operating system, command or API used, and a
  minimal example that reproduces the problem.
- Remove private or sensitive data from sample files and logs.

## Development

```bash
python -m pip install -e .
python -m unittest discover -s tests -v
```

Keep changes focused, add tests for behavior changes, and update the README when
user-facing commands or output change. Pull requests should explain the
motivation and summarize how the change was tested.

## Data and privacy

Data Blaster profiles input locally. Do not include real customer or sensitive
data in issues, tests, or pull requests. Example datasets should be synthetic
or otherwise safe to publish.
