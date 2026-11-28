import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main():
    async with asyncio.timeout(5):
        async with streamablehttp_client('http://127.0.0.1:8769/mcp') as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                expected = {'server_info','list_projects','list_files','read_file','write_file','git_inspect','run_command','get_job_status','get_job_logs','cancel_job','delete_file','move_file','inspect_artifact','export_artifact','search_code','apply_changes','run_pipeline','continue_job','list_jobs','read_job_file','apply_job_changes','make_directory','git_commit_branch','run_terminal','terminal_write','terminal_resize','run_batch','wait_jobs','request_docker_build','get_docker_build_status'}
                assert expected <= names, names
                print('MCP tools:', ', '.join(sorted(names)))
                result = await session.call_tool('list_projects', {})
                assert not result.isError, result
                print('Local list_projects:', result.model_dump_json())

if __name__ == '__main__': asyncio.run(main())
