import asyncio
import sys
import traceback


def retryable_connection_error(exc, types):
    if isinstance(exc, BaseExceptionGroup):
        return bool(exc.exceptions) and all(retryable_connection_error(e, types) for e in exc.exceptions)
    return isinstance(exc, types)

async def main():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with asyncio.timeout(5):
        async with streamablehttp_client('http://127.0.0.1:8769/mcp') as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                expected = {'server_info','list_projects','list_files','read_file','write_file','git_inspect','run_command','get_job_status','get_job_logs','cancel_job','delete_file','move_file','inspect_artifact','export_artifact','search_code','apply_changes','run_pipeline','continue_job','list_jobs','read_job_file','apply_job_changes','make_directory','git_commit_branch','run_terminal','terminal_write','terminal_resize','run_batch','wait_jobs','request_docker_build','get_docker_build_status','create_project','project_profile','run_project_action','create_task','get_task','update_task','run_web_check','run_with_dependencies','request_dependency_bundle','get_dependency_bundle_status','request_deployment','get_deployment_status','capability_catalog','invoke_capability'}
                assert expected <= names, names
                print('MCP tools:', ', '.join(sorted(names)))
                result = await session.call_tool('list_projects', {})
                assert not result.isError, result
                print('Local list_projects:', result.model_dump_json())

def cli():
    import argparse
    import httpx
    parser = argparse.ArgumentParser(description='Verify MCP readiness and discovery')
    parser.add_argument('--verbose', action='store_true', help='Show full traceback for transient connection errors')
    args = parser.parse_args()
    try:
        asyncio.run(main())
        return 0
    except Exception as exc:
        if not args.verbose and retryable_connection_error(exc, (httpx.ConnectError, httpx.ConnectTimeout, ConnectionRefusedError, TimeoutError)):
            print('MCP not ready: connection failed or timed out; retrying is safe.', file=sys.stderr)
        else:
            traceback.print_exc()
        return 1

if __name__ == '__main__': sys.exit(cli())

