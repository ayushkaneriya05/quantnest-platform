import { createSlice } from "@reduxjs/toolkit";

const initialState = {
  isConnected: false,
  manualTradingTerminalUpdate: null,
  paperLastMessage: null,
};

const websocketSlice = createSlice({
  name: "websocket",
  initialState,
  reducers: {
    clearPrivateUpdates: (state) => {
      state.manualTradingTerminalUpdate = null;
      state.paperLastMessage = null;
    },
    setConnected: (state, action) => {
      state.isConnected = action.payload;
    },
    setManualTradingTerminalUpdate: (state, action) => {
      state.manualTradingTerminalUpdate = action.payload;
    },
    setPaperLastMessage: (state, action) => {
      state.paperLastMessage = action.payload;
    },
  },
});

export const {
  clearPrivateUpdates,
  setConnected,
  setManualTradingTerminalUpdate,
  setPaperLastMessage,
} = websocketSlice.actions;

export default websocketSlice.reducer;
