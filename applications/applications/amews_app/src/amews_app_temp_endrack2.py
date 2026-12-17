import datetime
import json
import math
import shutil
import time
from madsci.common.types.workflow_types import WorkflowDefinition
from madsci.common.types.step_types import StepDefinition
from madsci.experiment_application import ExperimentApplication
from madsci.common.types.experiment_types import ExperimentDesign
from madsci.client.node.rest_node_client import RestNodeClient
from madsci.common.types.datapoint_types import DataPoint
from pathlib import Path
from utils.generate_protocol import generate_protocol
from utils.assign_timestamps import assign_timestamps
from utils.create_sample_file import create_sample_file
from utils.AMEWS_types import AMEWS_tube
from utils.big_kahuna_protocol_types import BigKahunaProtocol
from utils.parse_input_csv import parse_input_csv
from data_processing.current_data_processing import run_analysis
from data_processing.icp_processing import convert_report
from data_processing.unpack_container import unpack_self_container
from utils.create_sample_file_fixed_protocol import write_sampleinfo
import os
import pandas as pd
class AMEWSApp(ExperimentApplication):
    """A demonstration and benchmarking experimental application: mixing colors autonomously."""
    bypass = "192.168.8.10,10.9.44.7,localhost,127.0.0.1"
    os.environ.pop("http_proxy", None)
    os.environ.pop("https_proxy", None)
    os.environ["no_proxy"] = bypass
    os.environ.pop("HTTP_PROXY", None)
    os.environ.pop("HTTPS_PROXY", None)
    os.environ["NO_PROXY"] = bypass
    url = "http://10.9.44.7:8000/"
    data_server_url="http://10.9.44.7:8003/"
    workflow_directory = Path("../workflows").resolve()
    experiment_design = ExperimentDesign(experiment_name="AMEWS Cell Tests")
    network_output_path = Path("/run/user/1000/gvfs/smb-share:server=rapid200-nas0.local,share=rapid200-windows-share/BK RESULTS/").resolve()
    network_input_path = Path("/run/user/1000/gvfs/smb-share:server=rapid200-nas0.local,share=rapid200-windows-share/INPUTS").resolve()
    output_path = Path("/home/aarl/Documents/AMEWS_output").resolve()
    def get_latest_datapoint_value_by_label(self, label: str):
        """Get the latest datapoint by label."""
        success = False
        while not success:
            try:
                datapoints = self.data_client.query_datapoints(lambda dp: dp.label == label)
                success = True
            except Exception as e:
                time.sleep(5)
        if not datapoints:
            return None
        datapoint =  sorted(datapoints.values(), key=lambda x: x.data_timestamp, reverse=True)[0]
        return datapoint.value
    def find_file_datapoint(self, datapoints: list[DataPoint], protocol_id: int, key_string: str, suffix=".xml"):
        """Find the file associated with a protocol."""
        protocol_id = str(protocol_id)
        for dp in datapoints.values():
            if dp.data_type == "file" and key_string+"_" + protocol_id in dp.path:
                output_path = self.output_path / (key_string + "_" + protocol_id + suffix)
                success = False
                while not success:
                    try:
                        self.data_client.save_datapoint_value(dp.datapoint_id, output_path)
                        success = True
                    except Exception as e:
                        time.sleep(5)
                try:
                    self.data_client.save_datapoint_value(dp.datapoint_id, self.network_output_path / (key_string + "_" + protocol_id + suffix))
                except Exception as e:
                    print(f"Unable to write to network drive: {e}")
        return str(output_path)
    def safe_workflow_run(self, workflow_path, workflow_json_args=None, workflow_files=None, await_completion=True):
        success = False
        while not success:
            try:
                workflow = self.workcell_client.start_workflow(workflow_path, json_inputs=workflow_json_args, file_inputs=workflow_files, await_completion=await_completion) 
                success = True
            except Exception as e:
                time.sleep(5)
        return workflow
            

if __name__ == "__main__":
    experiment_app = AMEWSApp(lab_server_url="http://10.9.44.7:8000/")
    current_time = datetime.datetime.now()
    experiment_app.workcell_client.retry = True
    with experiment_app.manage_experiment(
        run_name=f"AMEWS Experiment Run {current_time}",
        run_description=f"Run for AMEWS experiment, started at ~{current_time}",
    ):
        experiment_app.output_path = experiment_app.output_path
        labjack_client = RestNodeClient("http://10.9.44.10:2001")
        containers = []
        sampled_racks = []
        measured_racks = []
        bk_workflow = None
        icp_workflow = None
        input_locations = ["supply_slot_1_linear", "supply_slot_2_linear", "supply_slot_3_linear", "supply_slot_4", "supply_slot_5"]
        setup_json = {}
        setup_files = {}
        experiment_label = "Y:/BK RESULTS\\BK_AMEWS_24cell_20260721_164908" 
        experiment_folder = experiment_label.replace("Y:/BK RESULTS\\", "")
        experiment_app.network_output_path = experiment_app.network_output_path / experiment_folder
        experiment_app.output_path = experiment_app.output_path / experiment_folder
        try:
            if not experiment_app.network_output_path.exists():
                experiment_app.network_output_path.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            print(f"Unable to create network output path: {e}")
        experiment_app.output_path.mkdir(parents=True, exist_ok=True)
        datapoints = experiment_app.data_client.query_datapoints({"label": experiment_label})
        sequence_logs = [datapoint.value for datapoint in datapoints.values() if datapoint.data_type == "json" and "AS_sequence_log" in datapoint.value]
        sequence_log  = sequence_logs[0]
        for log in sequence_logs:
            if len(log["AS_sequence_log"]) >= len(sequence_log["AS_sequence_log"]):
                sequence_log = log
        
        sequence_log_pd = pd.read_json(json.dumps(sequence_log["AS_sequence_log"]))
        log_names = ["load_log.log", "blank_log.log", "fill_log.log"]
        i = 0
        for index, row in sequence_log_pd.iterrows():
            log_name = log_names[i] if i < len(log_names) else "sample_rack_" + str(i - len(log_names) + 1) + ".log"
            sequence_log_pd.at[index, "AS log"] = log_name
            i += 1
        sequence_log_pd.to_csv(experiment_app.output_path / "AS_sequence_log.csv", index=False)
        try:
            sequence_log_pd.to_csv(experiment_app.network_output_path / "AS_sequence_log.csv", index=False)
        except Exception as e:
            print(f"Unable to write to network drive: {e}")
        num_tube_racks = 0
        containers = []
        rack_ids = []
        
        for step in sequence_log["AS_sequence_log"]:
            if "load" in step["category"]:
                setup_json["load_protocol"] = step["ID"]
                setup_files["load_prompts_file"] = experiment_app.find_file_datapoint(datapoints, step["ID"], "prompts")
                setup_files["load_chem_file"] = experiment_app.find_file_datapoint(datapoints, step["ID"], "chem")
            if "blank" in step["category"]:
                setup_json["blank_protocol"] = step["ID"]
                setup_files["blank_prompts_file"] = experiment_app.find_file_datapoint(datapoints, step["ID"], "prompts")
                setup_files["blank_chem_file"] = experiment_app.find_file_datapoint(datapoints, step["ID"], "chem")
            if "fill" in step["category"]:
                setup_json["fill_protocol"] = step["ID"]
                setup_files["fill_prompts_file"] = experiment_app.find_file_datapoint(datapoints, step["ID"], "prompts")
                setup_files["fill_chem_file"] = experiment_app.find_file_datapoint(datapoints, step["ID"], "chem")
            if "rack1" in step["category"]:
                setup_json["sample_protocol"] = step["ID"]
                setup_files["sample_prompts_file"] = experiment_app.find_file_datapoint(datapoints, step["ID"], "prompts")
                setup_files["sample_chem_file"] = experiment_app.find_file_datapoint(datapoints, step["ID"], "chem")
            if "rack" in step["category"]:
                num_tube_racks += 1
                containers.append(step["container"])
                rack_ids.append(step["ID"])
        final_racks = []
        for container in containers:
            container_path = experiment_app.find_file_datapoint(datapoints, container, "Active", suffix=".json")
            with open(container_path, "r") as f:
                rack = json.load(f)
                final_racks.append(rack)
        icp_workflow = None
        bk_workflow = None
        bk_step_counter = 0


        #mk 20260722 manual processing finisehd bk of rack2. open door, transfer from bk, close door
        sampled_racks = [final_racks[0]] #mk
        measured_racks = [final_racks[0]] #mk
        barcode = "000000"
        rack = final_racks[len(sampled_racks)]
        experiment_app.safe_workflow_run(experiment_app.workflow_directory / "open_door.workflow.yaml")
        experiment_app.safe_workflow_run(
        experiment_app.workflow_directory / "transfer_from_bk.workflow.yaml", workflow_json_args={"target_location": input_locations[len(sampled_racks)]}
        )
        experiment_app.safe_workflow_run(experiment_app.workflow_directory / "close_door.workflow.yaml")

        for index, row in sequence_log_pd.iterrows():
            if row["category"] == "rack" + str(len(sampled_racks)+1):
                sequence_log_pd.at[index, "barcode"] = str(barcode)
        try:
            datapoint_id = bk_workflow.get_datapoint_id(step_key="sample")
            datapoint = experiment_app.data_client.get_datapoint(datapoint_id)
            filename = "sample_rack_" + str(len(sampled_racks) + 1) + ".log"
            experiment_app.data_client.save_datapoint_value(
                datapoint_id,
                experiment_app.network_output_path / filename
            )
        except Exception as e:
            print(f"Unable to write protocol to network drive: {e}")
        
        try:
            sequence_log_pd.to_csv(experiment_app.output_path / "AS_sequence_log.csv", index=False)
            sequence_log_pd.to_csv(experiment_app.network_output_path / "AS_sequence_log.csv", index=False)
        except Exception as e:
            print(f"Unable to write to network drive: {e}")
        
        sampled_racks.append(final_racks[len(sampled_racks)])
        sampled_racks[-1]["barcode"] = barcode
        with open(experiment_app.output_path / ("Active_" + str(sampled_racks[-1]["code"])+ "_updated.json"), "w") as f:
            json.dump(sampled_racks[-1], f, indent=4)
        try: 
            with open(experiment_app.network_output_path / ("Active_" + str(sampled_racks[-1]["code"])+ "_updated.json"), "w") as f:
                json.dump(sampled_racks[-1], f, indent=4)
        except Exception as e:
            print(f"Unable to write to network drive: {e}")
        #mk end of manual processing edited section len(sampled_racks) = 1, len(measured_racks) = 0, bk and icp workflows none


        while len(measured_racks) < num_tube_racks:
            try: 
                bk_workflow = experiment_app.workcell_client.query_workflow(bk_workflow.workflow_id) if bk_workflow else None
                icp_workflow = experiment_app.workcell_client.query_workflow(icp_workflow.workflow_id) if icp_workflow else None
            except Exception as e:
                print("query_failed: " + str(e))
            if bk_workflow and bk_workflow.status.completed:
                rack = final_racks[len(sampled_racks)]
                experiment_app.safe_workflow_run(experiment_app.workflow_directory / "open_door.workflow.yaml")
                experiment_app.safe_workflow_run(
                experiment_app.workflow_directory / "transfer_from_bk.workflow.yaml", workflow_json_args={"target_location": input_locations[len(sampled_racks)]}
                )
                experiment_app.safe_workflow_run(experiment_app.workflow_directory / "close_door.workflow.yaml")
                barcode = "000000" #experiment_app.data_client.get_datapoint_value(bk_workflow.get_datapoint_id(step_key="barcode", label="json_result"))
                if len(sampled_racks) == 0:
                    for index, row in sequence_log_pd.iterrows():
                        if row["category"] in ["load1", "fill1", "blank1", "rack1"]:
                            sequence_log_pd.at[index, "barcode"] = str(barcode)
                    for step in bk_workflow.steps:
                        if step.key is not None and step.key in ["sample", "fill", "blank", "load"]:
                            datapoint_id = bk_workflow.get_datapoint_id(step_key=step.key)
                            datapoint = experiment_app.data_client.get_datapoint(datapoint_id)
                            if step.key == "sample":
                                filename = "sample_rack_" + str(len(sampled_racks) + 1) + ".log"
                            else:
                                filename = step.key +  "_log.log"
                            success = False
                            while not success:
                                try:
                                    experiment_app.data_client.save_datapoint_value(
                                    datapoint_id, 
                                    experiment_app.output_path / filename
                                    )
                                    success = True
                                except Exception as e:
                                    time.sleep(5)
                                
                            try:
                                
                                experiment_app.data_client.save_datapoint_value(
                                datapoint_id, 
                                experiment_app.network_output_path /  filename
                                )
                    
                            except Exception as e:
                                print(f"Unable to write protocol to network drive: {e}") 

                
                else:
                    for index, row in sequence_log_pd.iterrows():
                        if row["category"] == "rack" + str(len(sampled_racks)+1):
                            sequence_log_pd.at[index, "barcode"] = str(barcode)
                    datapoint_id = bk_workflow.get_datapoint_id(step_key="sample")
                    datapoint = experiment_app.data_client.get_datapoint(datapoint_id)
                    filename = "sample_rack_" + str(len(sampled_racks) + 1) + ".log"
                    success = False
                    while not success:
                        try:
                            experiment_app.data_client.save_datapoint_value(
                                datapoint_id, 
                                experiment_app.output_path / filename
                            )
                            success = True
                        except Exception as e:
                            time.sleep(5)
                    try:
                        
                        experiment_app.data_client.save_datapoint_value(
                        datapoint_id, 
                        experiment_app.network_output_path / filename
                        )
            
                    except Exception as e:
                        print(f"Unable to write protocol to network drive: {e}")
                try:
                    sequence_log_pd.to_csv(experiment_app.output_path / "AS_sequence_log.csv", index=False)
                    sequence_log_pd.to_csv(experiment_app.network_output_path / "AS_sequence_log.csv", index=False)
                except Exception as e:
                    print(f"Unable to write to network drive: {e}")
                
                sampled_racks.append(final_racks[len(sampled_racks)])
                sampled_racks[-1]["barcode"] = barcode
                with open(experiment_app.output_path / ("Active_" + str(sampled_racks[-1]["code"])+ "_updated.json"), "w") as f:
                    json.dump(sampled_racks[-1], f, indent=4)
                try: 
                    with open(experiment_app.network_output_path / ("Active_" + str(sampled_racks[-1]["code"])+ "_updated.json"), "w") as f:
                        json.dump(sampled_racks[-1], f, indent=4)
                except Exception as e:
                    print(f"Unable to write to network drive: {e}")

                bk_workflow = None

            if bk_workflow is None and len(sampled_racks) < num_tube_racks:
                
                experiment_app.safe_workflow_run(experiment_app.workflow_directory / "open_door.workflow.yaml")
                experiment_app.safe_workflow_run(
                experiment_app.workflow_directory / "transfer_to_bk.workflow.yaml", workflow_json_args={"source_location": input_locations[len(sampled_racks)]}
                )
                experiment_app.safe_workflow_run(experiment_app.workflow_directory / "close_door.workflow.yaml")
            
                
                if len(sampled_racks) == 0:
                    
                    bk_workflow = experiment_app.safe_workflow_run(
                        experiment_app.workflow_directory / "run_bk_setup.workflow.yaml", workflow_json_args=setup_json, workflow_files=setup_files,
                        await_completion = False
                    )
                else:
                
                    library_id = rack_ids[len(sampled_racks)]
                    chem_file = experiment_app.find_file_datapoint(datapoints, library_id, "chem")
                    prompts_file = experiment_app.find_file_datapoint(datapoints, library_id, "prompts")
                    bk_workflow = experiment_app.safe_workflow_run(
                        experiment_app.workflow_directory / "run_bk_fp.workflow.yaml", workflow_json_args={"library_id": library_id}, workflow_files= {"chem_file": chem_file, "prompts_file": prompts_file}, await_completion=False
                    )
                
                
            # if icp_workflow is None and len(sampled_racks) > len(measured_racks):
            #         labjack_state = labjack_client.get_state()
            #         if labjack_state["volumes"]["AIN0"] > 0.95*113.56:
            #             print("Not enough space in barrel, will not run icp yet")
            #         else:
                        
            #             autosampler, items, code, last_dataset = unpack_self_container(sampled_racks[len(measured_racks)])
            #             sample_info_file_path = write_sampleinfo(
            #                                 autosampler = autosampler,
            #                                 batch=code,
            #                                 items=items,
            #                                 description="Sample information file for Mina HTS 3",
            #                                 calibrate=True,
            #                                 rinse=True,
            #                                 method="Mina_hts_v03",
            #                             )

            #             experiment_app.safe_workflow_run(
            #                 experiment_app.workflow_directory / "transfer_to_icp.workflow.yaml", workflow_json_args={"source_location": input_locations[len(measured_racks)]}
            #             )
            #             pump_workflow = experiment_app.safe_workflow_run(
            #                 experiment_app.workflow_directory / "icp_pump.workflow.yaml", await_completion=False
            #             )
            #             icp_workflow = experiment_app.safe_workflow_run(
            #             experiment_app.workflow_directory / "run_icp.workflow.yaml", workflow_json_args={"dataset_name": last_dataset}, workflow_files= { "sample_info_file": str(sample_info_file_path)}, await_completion=False)

                    
            # if icp_workflow and icp_workflow.status.completed:
            #         pump_workflow = experiment_app.safe_workflow_run(
            #                 experiment_app.workflow_directory / "icp_pump.workflow.yaml", await_completion=False
            #             )
            #         experiment_app.safe_workflow_run(
            #                 experiment_app.workflow_directory / "transfer_from_icp.workflow.yaml", workflow_json_args={"target_location": input_locations[len(measured_racks)]}
            #             )
            #         measured_racks.append(sampled_racks[len(measured_racks)])
            #         success = False
            #         while not success:
            #             try:
            #                 experiment_app.data_client.save_datapoint_value(
            #                         icp_workflow.get_datapoint_id(step_key="icp_analysis"), experiment_app.output_path / ("run_"+code+".csv"))
            #                 success = True
            #             except Exception as e:
            #                 time.sleep(5)
            #         try:
            #             #convert_report(str(experiment_app.output_path / ("run_"+code+".csv")))
            #             experiment_app.data_client.save_datapoint_value(
            #                 icp_workflow.get_datapoint_id(step_key="icp_analysis"), experiment_app.network_output_path / ("run_"+code+".csv"))
            #             #convert_report(str(experiment_app.network_output_path / ("run_"+code+".csv")))
            #             #run_analysis(experiment_app.network_output_path, len(sampled_racks),  num_cells)
                    
            #         except Exception as e:
            #             print(e)
            #             print("unable to write results to network")
            #         icp_workflow = None
            time.sleep(1)
                    