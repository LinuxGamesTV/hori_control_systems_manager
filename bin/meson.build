conf = configuration_data()
conf.set('VERSION', meson.project_version())
conf.set('localedir', join_paths(prefix, get_option('localedir')))
conf.set('pkgdatadir', pkgdatadir)
conf.set('PYTHON', py_installation.full_path())
conf.set('pythondir', join_paths(prefix, py_path))
conf.set('icondir', join_paths(prefix, icondir))

configure_file(
  input: 'hori_control_systems_manager.in',
  output: 'hori_control_systems_manager',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir')
)

hori_control_systems_manager = join_paths(meson.project_build_root(), 'bin', 'hori_control_systems_manager')
run_target('run',
  command: [hori_control_systems_manager],
)
run_target('run_debug',
  command: [hori_control_systems_manager, '--debug'],
)
