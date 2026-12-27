import { createSlice } from "@reduxjs/toolkit";

const initialState = {
  isConnected: false,
  manualTradingTerminalUpdate: null,
};

const websocketSlice = createSlice({
  name: "websocket",
  initialState,
  reducers: {
    clearPrivateUpdates: (state) => {
      state.manualTradingTerminalUpdate = null;
    },
    setConnected: (state, action) => {
      state.isConnected = action.payload;
    },
    setManualTradingTerminalUpdate: (state, action) => {
      state.manualTradingTerminalUpdate = action.payload;
    },
  },
});

export const {
  clearPrivateUpdates,
  setConnected,
  setManualTradingTerminalUpdate,
} = websocketSlice.actions;

export default websocketSlice.reducer;
