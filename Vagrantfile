# -*- mode: ruby -*-
# vi: set ft=ruby :

# Workaround: macOS Ruby 3.3 Socket.tcp non-blocking connect bug where connect_timeout
# leaves SO_ERROR uninspected on ECONNREFUSED, reporting closed ports as open.
begin
  require 'vagrant/util/is_port_open'
  module Vagrant
    module Util
      module IsPortOpen
        def is_port_open?(host, port)
          begin
            s = Socket.tcp(host, port, connect_timeout: 0.1)
            err = s.getsockopt(Socket::SOL_SOCKET, Socket::SO_ERROR).int
            s.close
            return false if err != 0
            true
          rescue Errno::ETIMEDOUT, Errno::ECONNREFUSED, Errno::EHOSTUNREACH, \
              Errno::ENETUNREACH, Errno::EACCES, Errno::ENOTCONN, Errno::EALREADY
            false
          end
        end
        module_function :is_port_open?
      end
    end
  end
rescue LoadError
end

# Beluga Vagrantfile
# D1: Subnet 192.168.77.x (Mapped directly to VMware Fusion vmnet12)
# D2: Single Master (master-1) + 3 Workers (worker-1..3)
# D8: Dynamic RAM Sizing via configs/cluster.env
# D11: APISIX 게이트웨이 + MetalLB 기반 포트 80 통일 — NodePort 포워딩 불필요
#      호스트에서 *.local.beluga.internal → 192.168.77.200:80 으로 직접 접근

require 'yaml'

config_file = File.expand_path('../configs/cluster.env', __FILE__)
env_vars = {}
if File.exist?(config_file)
  File.readlines(config_file).each do |line|
    line.strip!
    next if line.empty? || line.start_with?('#')
    key, value = line.split('=', 2)
    env_vars[key] = value.gsub(/\A"|"\Z/, '') if key && value
  end
end

subnet = env_vars['SUBNET_PREFIX'] || '192.168.77'
# D-UPS-13 (#103): the box is pinned in configs/cluster.env (name, exact version, kube-ready-box catalog
# URL) with no default here, so a missing or loose pin fails instead of taking whatever is newest.
# scripts/cluster/vagrant-box-pin.py keeps this, the cluster.env pin and the SHA-256 lock in agreement.
box_name, box_version, box_url = %w[BOX_NAME BOX_VERSION BOX_URL].map do |key|
  value = env_vars[key].to_s
  raise "configs/cluster.env: #{key} is required (D-UPS-13 Vagrant box pin)" if value.empty?
  value
end
unless box_version.match?(/\A\d+\.\d+\.\d+\z/)
  raise "configs/cluster.env: BOX_VERSION must be an exact X.Y.Z version, got #{box_version.inspect} (D-UPS-13)"
end

master_cpus = (ENV['MASTER_CPUS'] || env_vars['MASTER_CPUS'] || 2).to_i
master_memory = (ENV['MASTER_MEMORY'] || env_vars['MASTER_MEMORY'] || 4096).to_i

worker_cpus = (ENV['WORKER_CPUS'] || env_vars['WORKER_CPUS'] || 4).to_i
worker_memory = (ENV['WORKER_MEMORY'] || env_vars['WORKER_MEMORY'] || 8192).to_i

nodes = [
  { name: 'master-1', ip: "#{subnet}.10", cpus: master_cpus, memory: master_memory, role: 'master' },
  { name: 'worker-1', ip: "#{subnet}.21", cpus: worker_cpus, memory: worker_memory, role: 'worker' },
  { name: 'worker-2', ip: "#{subnet}.22", cpus: worker_cpus, memory: worker_memory, role: 'worker' },
  { name: 'worker-3', ip: "#{subnet}.23", cpus: worker_cpus, memory: worker_memory, role: 'worker' }
]

Vagrant.configure("2") do |config|
  config.vm.box = box_name
  config.vm.box_version = box_version   # exact: Vagrant reads "X.Y.Z" as "= X.Y.Z"
  # The catalog publishes each provider's SHA-256 and Vagrant verifies the download against it;
  # box_download_checksum would be ignored for a catalog URL (see vagrant-box-pin.py).
  config.vm.box_url = box_url
  config.vm.boot_timeout = 300   # D: 충분한 부트 시간 확보로 동시 기동 타임아웃 방지
  config.ssh.insert_key = false

  nodes.each do |node|
    config.vm.define node[:name] do |node_config|
      node_config.vm.hostname = node[:name]
      node_config.vm.network "private_network", ip: node[:ip], netmask: "255.255.255.0", vnet: "vmnet12"

      # D11: APISIX + MetalLB 기반 접근 — NodePort 포워딩 불필요
      # 호스트에서 192.168.77.200 (MetalLB LB IP)으로 직접 접근
      # Kafka만 NodePort 유지 (클라이언트 직접 연결 필요)
      if node[:role] == 'master'
        node_config.vm.network "forwarded_port", guest: 30094, host: (env_vars['HOST_PORT_KAFKA'] || 9094).to_i, auto_correct: true
      end

      # Provider configuration
      ["vmware_fusion", "vmware_desktop"].each do |provider_name|
        node_config.vm.provider provider_name do |v|
          v.vmx["numvcpus"] = node[:cpus]
          v.vmx["memsize"] = node[:memory]
          v.vmx["ethernet0.pcislotnumber"] = "160"
          v.vmx["ethernet1.pcislotnumber"] = "256"
          v.gui = false
          v.linked_clone = true   # D: COW 링크드 클론으로 VM 생성 시간 단축
        end
      end

      node_config.vm.provider "virtualbox" do |vb|
        vb.cpus = node[:cpus]
        vb.memory = node[:memory]
        vb.gui = false
      end

      node_config.vm.provision "shell", inline: <<-SHELL
        sudo mkdir -p /etc/beluga
        echo "ROLE=#{node[:role]}" | sudo tee /etc/beluga/node.env
        echo "NODE_NAME=#{node[:name]}" | sudo tee -a /etc/beluga/node.env
        echo "NODE_IP=#{node[:ip]}" | sudo tee -a /etc/beluga/node.env
      SHELL
    end
  end
end
