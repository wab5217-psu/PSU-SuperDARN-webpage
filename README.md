# SuperDARN PSU

This is the code for the PSU SuperDARN web site. The site provides some background information on the group and a 
page to display real-time feeds from the four SuperDARN radars operated by the group. The real-time data feed is provided
through a socket connection to ports on the host system.

The browser connects to the North and South WebSocket feeds on ports 8765 and
8766. Set their shared destination IP in `radar_config.js` when moving the
feed to another host. Both ports must be reachable by the browsers displaying
the real-time page.

## Local Setup

The pydmap scripts connect to the ports for the various radars and server to forward the data to the SocketReader scripts, which 
generate the plots from the data feeds. The shell script start_processes.sh starts all of the processes for the real-time feed. The 
script stop_processes.sh will kill them off or restart them.

For the initial set up, two subdirectories must be created. An empty directory "logs" is needed for the various log files that will
be created by the real-time feeds. A second directory "daily_plots" must be created as a symbolic link to the summary plot archive. 

Clone the files into the directory pointed to for the web the create the two sub directories. 
