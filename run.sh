#!/bin/bash

# Parar el servicio icebox si esta corriendo
pkill -f icebox 2>/dev/null

# Limpiar archivos y carpetas de ice_bbdd
if [ -d "ice_bbdd" ]; then
    rm -rf ice_bbdd/*
    echo "Carpeta ice_bbdd limpiada."
else
    echo "La carpeta ice_bbdd no existe, skippeo la limpieza."
fi

sleep 2

icebox --Ice.Config=icebox.config &

sleep 4

tmux -f .tmux.conf new-session -d -s session
tmux -f .tmux.conf split-window -v
tmux -f .tmux.conf split-window -h
tmux -f .tmux.conf split-window -v
tmux -f .tmux.conf send-keys -t session:0.0 "./media_directory.py directory.config" C-m
tmux -f .tmux.conf send-keys -t session:0.1 "./media_server.py server.config" C-m

sleep 2

tmux -f .tmux.conf send-keys -t session:0.2 "./media_render.py render.config" C-m

sleep 3

tmux -f .tmux.conf send-keys -t session:0.3 "./media_control_v3.py control.config" C-m
tmux -f .tmux.conf attach-session -t session
